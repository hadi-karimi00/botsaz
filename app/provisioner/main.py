"""Provisioner internal API. Only this service talks to Docker (via socket-proxy)."""
import json
import os
import secrets
import uuid
from pathlib import Path
from threading import Lock

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.resources import BASE_CPU, BASE_MEMORY, BASE_PIDS
from app.provisioner import resources
from app.provisioner.driver import BackupError, DockerDriver

settings = get_settings()
driver = DockerDriver(
    docker_host=os.environ.get("DOCKER_HOST", "tcp://docker-socket-proxy:2375"),
    mariadb_host=settings.mariadb_host,
    mariadb_user=settings.mariadb_provisioner_user,
    mariadb_password=settings.mariadb_provisioner_password,
    mariadb_port=settings.mariadb_port,
    customerdata_network=settings.customerdata_network,
    backup_dir=os.environ.get("BACKUP_DIR", "/backups"),
    edge_network=os.environ.get("EDGE_NETWORK", "botsaz_edge"),
)

app = FastAPI(title="provisioner")
jobs: dict[str, dict] = {}
job_lock = Lock()
job_dir = Path(os.environ.get("BACKUP_DIR", "/backups")) / "jobs"


def require_key(x_api_key: str = Header(default="")) -> None:
    if not settings.provisioner_api_key or settings.provisioner_api_key.startswith("change-me"):
        raise HTTPException(503, "configure provisioner key")
    if not secrets.compare_digest(x_api_key or "", settings.provisioner_api_key):
        raise HTTPException(status_code=401, detail="invalid api key")


class Limits(BaseModel):
    cpu: float = BASE_CPU
    mem_mb: int = BASE_MEMORY
    pids: int = BASE_PIDS


class ProvisionRequest(BaseModel):
    job_id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    slug: str = Field(pattern=r"^u-(?:[0-9a-f]{8}|[0-9a-f]{20})$")
    image: str
    delivery_mode: str = "polling"  # polling | webhook
    domain: str | None = None
    bot_username: str | None = None
    bot_token: str
    admin_telegram_id: int
    db_name: str
    db_user: str
    db_password: str
    max_connections: int = 20
    limits: Limits = Limits()


class DeleteRequest(BaseModel):
    db_name: str
    db_user: str
    db_password: str
    backup: bool = True
    sqlite: bool = False


def _run_job(job_id: str, req: ProvisionRequest) -> None:
    job = jobs[job_id]

    def stage_cb(stage: str) -> None:
        job["stage"] = stage

    try:
        result = driver.provision(
            stage_cb,
            slug=req.slug, image=req.image, delivery_mode=req.delivery_mode,
            domain=req.domain, bot_token=req.bot_token, bot_username=req.bot_username,
            admin_telegram_id=req.admin_telegram_id,
            db_name=req.db_name, db_user=req.db_user, db_password=req.db_password,
            max_connections=req.max_connections,
            cpu=req.limits.cpu, mem_mb=req.limits.mem_mb, pids_limit=req.limits.pids,
        )
        job.update(status="done", stage="done", **result)
    except Exception as exc:
        msg = str(exc)
        # Never leak the bot token through job errors.
        msg = msg.replace(req.bot_token, "***") if req.bot_token else msg
        job.update(status="failed", failed_stage=job["stage"], stage="failed", error=msg.replace(req.db_password, "***")[:2000])
    # Store only the result, never the request (which contains secrets).
    tmp = job_dir / f"{job_id}.tmp"
    tmp.write_text(json.dumps(job))
    tmp.replace(job_dir / job_id)
    with job_lock:
        jobs.pop(job_id, None)


@app.get("/health")
def health() -> dict:
    try:
        driver.client.ping()
        docker_ok = True
    except Exception:
        docker_ok = False
    return {"ok": docker_ok}


@app.get("/ready", dependencies=[Depends(require_key)])
def readiness() -> dict:
    errors = []
    try:
        client = driver.client
        client.ping()
    except Exception:
        errors.append("docker")
    else:
        try:
            client.images.get(settings.product_image)
            if settings.instance_mode == "webhook":
                client.images.get(settings.mirza_image)
                client.images.get(settings.pasargad_image)
        except Exception:
            errors.append("image")
        try:
            client.networks.get(driver.customerdata_network)
            if settings.instance_mode != "polling":
                client.networks.get(driver.edge_network)
        except Exception:
            errors.append("network")
    try:
        with driver._maria_conn() as connection:
            connection.ping(reconnect=False)
    except Exception:
        errors.append("mariadb")
    return {"ok": not errors, "errors": errors}


@app.post("/jobs/provision", status_code=202, dependencies=[Depends(require_key)])
def provision(req: ProvisionRequest, background: BackgroundTasks) -> dict:
    if req.image not in (settings.product_image, settings.mirza_image, settings.pasargad_image) or req.delivery_mode not in ("polling", "webhook", "tunnel"):
        raise HTTPException(400, "invalid product configuration")
    if req.image == settings.pasargad_image and (req.delivery_mode != "webhook" or not req.bot_username):
        raise HTTPException(400, "Pasargad requires a verified username and HTTPS webhook")
    if req.delivery_mode != "polling" and req.domain != settings.panel_domain:
        raise HTTPException(400, "domain required")
    job_id = req.job_id or uuid.uuid4().hex
    job_dir.mkdir(parents=True, exist_ok=True)
    with job_lock:
        if job_id not in jobs and not (job_dir / job_id).exists():
            jobs[job_id] = {"job_id": job_id, "status": "running", "stage": "queued", "error": None}
            background.add_task(_run_job, job_id, req)
    return {"job_id": job_id}


@app.get("/jobs/{job_id}", dependencies=[Depends(require_key)])
def get_job(job_id: str) -> dict:
    with job_lock:
        job = jobs.get(job_id)
        if job is None and len(job_id) == 32 and all(c in "0123456789abcdef" for c in job_id):
            path = job_dir / job_id
            if path.is_file():
                return json.loads(path.read_text())
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job


def _op(slug: str, fn) -> dict:
    try:
        fn()
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:500]) from exc


@app.get("/instances/{slug}/status", dependencies=[Depends(require_key)])
def runtime_status(slug: str) -> dict:
    try:
        return {"status": driver.status(slug)}
    except Exception as exc:
        raise HTTPException(502, "status unavailable") from exc


@app.get("/instances/{slug}/exists", dependencies=[Depends(require_key)])
def exists(slug: str) -> dict:
    return {"exists": driver.exists(slug)}


@app.post("/instances/{slug}/stop", dependencies=[Depends(require_key)])
def stop(slug: str) -> dict:
    return _op(slug, lambda: driver.stop(slug))


@app.post("/instances/{slug}/start", dependencies=[Depends(require_key)])
def start(slug: str) -> dict:
    return _op(slug, lambda: driver.start(slug))


@app.post("/instances/{slug}/restart", dependencies=[Depends(require_key)])
def restart(slug: str) -> dict:
    return _op(slug, lambda: driver.restart(slug))


@app.get("/instances/{slug}/logs", dependencies=[Depends(require_key)])
def logs(slug: str, tail: int = 100) -> dict:
    try:
        return {"logs": driver.logs(slug, tail=min(tail, 500))}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:500]) from exc


@app.delete("/instances/{slug}", dependencies=[Depends(require_key)])
def delete(slug: str, req: DeleteRequest) -> dict:
    try:
        result = driver.delete(slug, req.db_name, req.db_user, req.db_password, backup=req.backup, sqlite=req.sqlite)
        return {"ok": True, **result}
    except BackupError as exc:
        raise HTTPException(502, "backup_failed") from exc
    except Exception as exc:
        raise HTTPException(502, "delete_failed") from exc


@app.get("/instances/{slug}/resources", dependencies=[Depends(require_key)])
def resource_usage(slug: str) -> dict:
    try:
        return resources.sample(driver, slug)
    except Exception as exc:
        raise HTTPException(502, "resource_read_failed") from exc


@app.post("/instances/{slug}/resources/{memory}", dependencies=[Depends(require_key)])
def raise_resources(slug: str, memory: int) -> dict:
    try:
        return resources.increase(driver, slug, memory)
    except Exception as exc:
        raise HTTPException(502, "resource_update_failed") from exc
