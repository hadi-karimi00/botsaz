"""Docker driver for customer instances (sync SDK, called from worker threads).

Only this service may talk to Docker, and only through docker-socket-proxy
(DOCKER_HOST env). It provisions one product container per instance with
per-plan resource limits, an isolated per-instance egress network, and the
shared MariaDB via customerdata or private SQLite. It never joins `backend`.
"""
import gzip
import hashlib
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pymysql

import docker

log = logging.getLogger("provisioner")

SLUG_RE = re.compile(r"^u-(?:[a-f0-9]{8}|[a-f0-9]{20})$")
IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class ProvisionError(Exception):
    pass


class BackupError(ProvisionError):
    pass


class DockerDriver:
    def __init__(self, docker_host: str, mariadb_host: str, mariadb_user: str,
                 mariadb_password: str, mariadb_port: int, customerdata_network: str,
                 backup_dir: str = "/backups", edge_network: str = "botsaz_edge"):
        self._docker_host = docker_host
        self._client = None
        self.edge_network = edge_network
        self.mariadb_host = mariadb_host
        self.mariadb_user = mariadb_user
        self.mariadb_password = mariadb_password
        self.mariadb_port = mariadb_port
        self.customerdata_network = customerdata_network
        self.backup_dir = backup_dir

    @property
    def client(self):
        """Lazy connect with retry: socket-proxy may start after us."""
        if self._client is None:
            last_exc = None
            for _ in range(30):
                try:
                    self._client = docker.DockerClient(base_url=self._docker_host)
                    self._client.ping()
                    break
                except Exception as exc:  # noqa: BLE001 - retry loop
                    last_exc = exc
                    self._client = None
                    time.sleep(2)
            if self._client is None:
                raise ProvisionError(f"cannot connect to Docker at {self._docker_host}: {last_exc}")
        return self._client

    # ── MariaDB admin (provisioner user) ──────────────────────────────────────
    def _maria_conn(self):
        return pymysql.connect(
            host=self.mariadb_host, port=self.mariadb_port,
            user=self.mariadb_user, password=self.mariadb_password,
            autocommit=True, connect_timeout=10,
        )

    def create_db_and_user(self, db_name: str, db_user: str, db_password: str, max_connections: int) -> None:
        if not IDENT_RE.match(db_name) or not IDENT_RE.match(db_user):
            raise ProvisionError("invalid db/user identifier")
        with self._maria_conn() as conn, conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            cur.execute(
                "CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s WITH MAX_USER_CONNECTIONS %s",
                (db_user, db_password, int(max_connections)),
            )
            cur.execute(f"GRANT ALL PRIVILEGES ON `{db_name}`.* TO %s@'%%'", (db_user,))
            cur.execute("FLUSH PRIVILEGES")

    def drop_db_and_user(self, db_name: str, db_user: str) -> None:
        if not IDENT_RE.match(db_name) or not IDENT_RE.match(db_user):
            raise ProvisionError("invalid db/user identifier")
        with self._maria_conn() as conn, conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{db_name}`")
            cur.execute("DROP USER IF EXISTS %s@'%%'", (db_user,))
            cur.execute("FLUSH PRIVILEGES")

    # ── networks ──────────────────────────────────────────────────────────────
    def _ensure_egress_network(self, slug: str) -> str:
        name = f"fx-{slug}-egress"
        try:
            self.client.networks.get(name)
        except docker.errors.NotFound:
            self.client.networks.create(name, driver="bridge")
        return name

    def _remove_network_quiet(self, name: str) -> None:
        try:
            self.client.networks.get(name).remove()
        except Exception:
            pass

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def _container(self, slug: str):
        return self.client.containers.get(f"fx-{slug}")

    def provision(self, stage_cb, *, slug: str, image: str, delivery_mode: str,
                  domain: str | None, bot_token: str, admin_telegram_id: int,
                  db_name: str, db_user: str, db_password: str, max_connections: int,
                  cpu: float, mem_mb: int, pids_limit: int, bot_username: str | None = None) -> dict:
        if not SLUG_RE.match(slug):
            raise ProvisionError(f"invalid slug {slug!r}")
        from app.core.config import get_settings
        mirza = image == get_settings().mirza_image
        pasargad = image == get_settings().pasargad_image
        if pasargad and (delivery_mode != "webhook" or not bot_username):
            raise ProvisionError("Pasargad requires a verified username and HTTPS webhook")
        if mirza and delivery_mode != "webhook":
            raise ProvisionError("Mirza requires a direct HTTPS webhook")
        container_name = f"fx-{slug}"
        egress_net = f"fx-{slug}-egress"
        created_container = None
        try:
            stage_cb("creating_db")
            if not pasargad:
                self.create_db_and_user(db_name, db_user, db_password, max_connections)

            stage_cb("starting_container")
            try:
                self.client.images.get(image)
            except docker.errors.NotFound:
                raise ProvisionError(
                    f"product image {image!r} not present on this host — "
                    "build the corresponding image via docker compose --profile images build"
                )
            mem_bytes = int(mem_mb) * 1024 * 1024
            env = {
                "DB_HOST": self.mariadb_host,
                "DB_NAME": db_name,
                "DB_USER": db_user,
                "DB_PASS": db_password,
                "TELEGRAM_BOT_TOKEN": bot_token,
                "TELEGRAM_ADMIN_ID": str(admin_telegram_id),
                "URL_PATH": slug if delivery_mode != "polling" else "faoxima",
                "FAOXIMA_POLLING": "1" if delivery_mode == "polling" else "0",
                "DOMAIN": domain or "localhost",
            }
            labels = {"platform.managed": "true", "platform.instance_slug": slug}
            if pasargad:
                labels["platform.storage"] = "sqlite"
                env["BOT_USERNAME"] = bot_username
            if delivery_mode in ("webhook", "tunnel") and domain:
                ru = slug.replace("-", "_")
                labels.update({
                    "traefik.enable": "true",
                    f"traefik.http.routers.fx_{ru}.rule": f"Host(`{domain}`) && (Path(`/{slug}`) || PathPrefix(`/{slug}/`))",
                    f"traefik.http.services.fx_{ru}.loadbalancer.server.port": "80",
                })
                if delivery_mode == "webhook":
                    labels.update({
                        f"traefik.http.routers.fx_{ru}.entrypoints": "websecure",
                        f"traefik.http.routers.fx_{ru}.tls": "true",
                        f"traefik.http.routers.fx_{ru}.tls.certresolver": "le",
                    })
                else:  # tunnel
                    labels[f"traefik.http.routers.fx_{ru}.entrypoints"] = "web"
            created_container = self.client.containers.create(
                image, name=container_name, hostname=slug, environment=env, labels=labels,
                mem_limit=mem_bytes,
                memswap_limit=mem_bytes,
                nano_cpus=int(float(cpu) * 1e9),
                pids_limit=int(pids_limit),
                log_config={"type": "json-file", "config": {"max-size": "10m", "max-file": "3"}},
                restart_policy={"Name": "unless-stopped"},
                cap_drop=["ALL"],
                # Needed by this image's root entrypoint/supervisor: chown+chmod
                # the app tree, write config.php, drop privileges to www-data.
                # Without DAC_OVERRIDE/FOWNER the entrypoint dies on
                # "Permission denied" writing config.php (verified locally).
                cap_add=["CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"],
                security_opt=["no-new-privileges:true"],
            )
            self._ensure_egress_network(slug)
            self.client.networks.get(egress_net).connect(created_container)
            if not pasargad:
                self.client.networks.get(self.customerdata_network).connect(created_container)
            if delivery_mode in ("webhook", "tunnel"):
                # Traefik reaches the instance nginx via the edge network.
                self.client.networks.get(self.edge_network).connect(created_container)
            created_container.start()

            stage_cb("waiting_health")
            health_path = "app/" if mirza or pasargad else "panel/login.php"
            deadline = time.time() + 300
            while time.time() < deadline:
                created_container.reload()
                if created_container.status == "exited":
                    tail = created_container.logs(tail=30).decode(errors="replace")
                    raise ProvisionError(f"container exited during install; logs tail:\n{tail[-1500:]}")
                code, _ = created_container.exec_run(
                    ["curl", "-fs", f"http://127.0.0.1/{env['URL_PATH']}/{health_path}"],
                    stderr=False,
                )
                if code == 0:
                    break
                time.sleep(3)
            else:
                raise ProvisionError("instance did not become healthy within 300s (panel login check)")

            warning = None
            if delivery_mode in ("webhook", "tunnel") and domain:
                stage_cb("checking_webapp")
                if pasargad:
                    self.verify_pasargad(domain, slug)
                elif mirza:
                    self.verify_mirza(domain, slug)
                else:
                    self.verify_webapp(domain, slug)
                stage_cb("setting_webhook")
                warning = self._setup_webhook(domain, slug, bot_token)

            stage_cb("done")
            return {"container_id": created_container.id, "container_name": container_name, "menu_warning": warning}
        except Exception as exc:
            # Full cleanup on any failure (spec S3): container, network, DB.
            try:
                if created_container is not None:
                    created_container.remove(force=True)
            except Exception:
                pass
            self._remove_network_quiet(egress_net)
            try:
                if not pasargad:
                    self.drop_db_and_user(db_name, db_user)
            except Exception:
                pass
            if isinstance(exc, ProvisionError):
                raise
            raise ProvisionError(str(exc)) from exc

    @staticmethod
    def verify_pasargad(domain: str, slug: str) -> None:
        with httpx.Client(base_url=f"https://{domain}/{slug}/", timeout=5) as client:
            for attempt in range(6):
                try:
                    page = client.get("app/")
                    if (page.status_code != 200 or page.headers.get("X-Botsaz-Instance") != slug
                            or "telegram-web-app.js" not in page.text):
                        raise ValueError
                    for name, mime in (("app.js", "javascript"), ("app.css", "text/css")):
                        path = "webapp.php?asset=" + name
                        asset = client.get("app/" + path)
                        if (path not in page.text or asset.status_code != 200 or not asset.content
                                or mime not in asset.headers.get("content-type", "")):
                            raise ValueError
                    api = client.post("app/webapp.php", json={"action": "bootstrap"})
                    if api.status_code == 401 and api.json().get("ok") is False:
                        return
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
                if attempt < 5:
                    time.sleep(3)
        raise ProvisionError("Pasargad public Mini App check failed")

    @staticmethod
    def verify_mirza(domain: str, slug: str) -> None:
        with httpx.Client(base_url=f"https://{domain}/{slug}/", timeout=5) as client:
            for attempt in range(6):
                try:
                    page = client.get("app/")
                    if page.status_code != 200 or page.headers.get("X-Botsaz-Instance") != slug:
                        raise ValueError
                    paths = re.findall(r'(?:src|href)="\./((?:assets|js)/[\w.-]+\.(?:js|css))"', page.text)
                    if not any(x.endswith(".css") for x in paths) or not any(x.startswith("assets/index-") and x.endswith(".js") for x in paths):
                        raise ValueError
                    for path in paths:
                        asset = client.get("app/" + path)
                        mime = "javascript" if path.endswith(".js") else "text/css"
                        if asset.status_code != 200 or mime not in asset.headers.get("content-type", ""):
                            raise ValueError
                        if path.startswith("assets/index-") and path.endswith(".js"):
                            if f'basename:"/{slug}/app"' not in asset.text or f'origin+"/{slug}/api"' not in asset.text:
                                raise ValueError
                    api = client.get("api/miniapp?actions=user_info")
                    if api.status_code == 403 and api.json().get("status") is False:
                        return
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
                if attempt < 5:
                    time.sleep(3)
            raise ProvisionError("Mirza public Mini App check failed")

    @staticmethod
    def verify_webapp(domain: str, slug: str, attempts: int = 6) -> None:
        """Check the public TLS route and verify that it reaches this tenant."""
        with httpx.Client(base_url=f"https://{domain}", timeout=5) as client:
            for attempt in range(attempts):
                try:
                    page = client.get(f"/{slug}/app/")
                    if (page.status_code != 200 or page.headers.get("X-Botsaz-Instance") != slug
                            or "window.__APP_CONFIG__" not in page.text):
                        raise ProvisionError("unexpected Mini App response")
                    assets = re.findall(rf'(?:src|href)="(/{slug}/app/[^"\s?]+\.(?:js|css)(?:\?[^"\s]*)?)', page.text)
                    for suffix in ("/app.js", "/app.css", "/telegram-web-app.js"):
                        path = next((p for p in assets if p.split("?")[0].endswith(suffix)), None)
                        if not path:
                            raise ProvisionError("missing Mini App asset")
                        asset = client.get(path)
                        kind = "javascript" if suffix.endswith(".js") else "text/css"
                        if asset.status_code != 200 or not asset.content or kind not in asset.headers.get("content-type", ""):
                            raise ProvisionError("unavailable Mini App asset")
                    api = client.get(f"/{slug}/api/miniapp.php?actions=test_account_info")
                    if api.status_code != 401 or api.json().get("status") is not False:
                        raise ProvisionError("unexpected Mini App authentication response")
                    return
                except (httpx.HTTPError, ValueError, AttributeError, ProvisionError) as exc:
                    if attempt + 1 == attempts:
                        raise ProvisionError("public Mini App check failed") from exc
                    time.sleep(3)

    @staticmethod
    def _setup_webhook(domain: str, slug: str, bot_token: str) -> str | None:
        webhook_url = f"https://{domain}/{slug}/index.php"
        app_url = f"https://{domain}/{slug}/app/"
        secret = hashlib.sha256(f"{bot_token}_faoxima_webhook_secret".encode()).hexdigest()
        with httpx.Client(timeout=8) as client:
            def tg(method, **params):
                # Persist only known, safe diagnostics. HTTP errors may contain the bot token.
                for attempt in range(3):
                    delay = 1 + attempt
                    try:
                        resp = client.post(f"https://api.telegram.org/bot{bot_token}/{method}", json=params)
                        data = resp.json()
                        if resp.is_success and data.get("ok") and data.get("result"):
                            return data["result"]
                        code = resp.status_code
                        desc = str(data.get("description", "")).lower()
                        reason = f"http_{code}"
                        if "resolve host" in desc or "ip address" in desc:
                            reason = "dns"
                        elif "invalid webhook" in desc or "bad webhook" in desc:
                            reason = "bad_webhook"
                        if code == 429:
                            delay = int(data.get("parameters", {}).get("retry_after", 2))
                            if not 1 <= delay <= 5:
                                break
                        elif code < 500 and reason != "dns":
                            break
                    except httpx.TimeoutException:
                        reason = "timeout"
                    except httpx.HTTPError:
                        reason = "network"
                    except (ValueError, TypeError, AttributeError):
                        reason = "invalid_response"
                    if attempt < 2:
                        time.sleep(delay)
                raise ProvisionError(f"Telegram {method} {reason}")

            tg("setWebhook", url=webhook_url, secret_token=secret, drop_pending_updates=False)
            for attempt in range(3):
                info = tg("getWebhookInfo")
                if isinstance(info, dict) and info.get("url") == webhook_url:
                    break
                if attempt < 2:
                    time.sleep(1)
            else:
                # Do not delete a different webhook registered by another process.
                raise ProvisionError("Telegram getWebhookInfo mismatch")

            # Menu setup is optional. Its failure must never destroy a working tenant.
            try:
                menu = {"type": "web_app", "text": "مینی‌اپ", "web_app": {"url": app_url}}
                tg("setChatMenuButton", menu_button=menu)
                for attempt in range(3):
                    actual = tg("getChatMenuButton")
                    if isinstance(actual, dict) and actual.get("type") == "web_app":
                        web_app = actual.get("web_app")
                        if isinstance(web_app, dict) and web_app.get("url") == app_url:
                            return None
                    if attempt < 2:
                        time.sleep(1)
                return "Telegram getChatMenuButton mismatch"
            except ProvisionError as exc:
                return str(exc)

    def status(self, slug: str) -> str:
        if not SLUG_RE.fullmatch(slug):
            raise ProvisionError("invalid instance")
        try:
            container = self._container(slug)
        except docker.errors.NotFound:
            return "missing"
        if container.labels.get("platform.managed") != "true" or container.labels.get("platform.instance_slug") != slug:
            raise ProvisionError("invalid instance")
        return container.status

    def exists(self, slug: str) -> bool:
        try:
            self._container(slug)
            return True
        except docker.errors.NotFound:
            return False

    def stop(self, slug: str) -> None:
        self._container(slug).stop(timeout=15)

    def start(self, slug: str) -> None:
        self._container(slug).start()

    def restart(self, slug: str) -> None:
        self._container(slug).restart(timeout=15)

    def logs(self, slug: str, tail: int = 100) -> str:
        return self._container(slug).logs(tail=tail, timestamps=False).decode(errors="replace")

    def _backup(self, slug: str, db_name: str, db_user: str, password: str) -> str:
        # Run in the provisioner on the backend network, even for stopped tenants.
        directory = Path(self.backup_dir)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=directory) as dump:
                subprocess.run(
                    ["mariadb-dump", "--no-defaults", "--single-transaction", "--quick", "--hex-blob",
                     "--protocol=tcp", f"--host={self.mariadb_host}",
                     f"--port={self.mariadb_port}", f"--user={db_user}", db_name],
                    env={"PATH": os.environ.get("PATH", os.defpath), "MYSQL_PWD": password},
                    stdout=dump, stderr=subprocess.DEVNULL, check=True, timeout=90,
                )
                if not dump.tell():
                    raise BackupError("empty database backup")
                dump.seek(0)
                with tempfile.NamedTemporaryFile(dir=directory, delete=False, suffix=".part") as tmp:
                    partial = Path(tmp.name)
                    try:
                        with gzip.GzipFile(fileobj=tmp, mode="wb", compresslevel=3) as archive:
                            shutil.copyfileobj(dump, archive)
                        tmp.flush()
                        os.fsync(tmp.fileno())
                        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
                        target = directory / f"{slug}-{ts}.sql.gz"
                        os.replace(partial, target)
                    finally:
                        partial.unlink(missing_ok=True)
                return str(target)
        except (OSError, subprocess.SubprocessError) as exc:
            log.error("Backup failed for %s (%s)", slug, type(exc).__name__)
            raise BackupError("database backup failed") from exc

    def _backup_sqlite(self, slug, container):
        # The container is stopped. Keep WAL, journals and uploads with the database.
        directory = Path(self.backup_dir)
        try:
            if container is None or container.labels.get("platform.instance_slug") != slug:
                raise BackupError("missing tenant")
            directory.mkdir(parents=True, exist_ok=True)
            chunks, _ = container.get_archive("/var/www/pasargad/data")
            with tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False) as out:
                partial = Path(out.name)
                try:
                    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=3) as archive:
                        for chunk in chunks:
                            archive.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                    with tarfile.open(partial, "r:gz") as archive:
                        db = archive.getmember("data/bot.sqlite")
                        if not db.isfile() or archive.extractfile(db).read(16) != b"SQLite format 3\x00":
                            raise BackupError("invalid SQLite file")
                    target = directory / f"{slug}-{time.time_ns()}.tar.gz"
                    os.replace(partial, target)
                    return str(target)
                finally:
                    partial.unlink(missing_ok=True)
        except Exception as exc:
            raise BackupError("SQLite backup failed") from exc

    def delete(self, slug: str, db_name: str, db_user: str, db_password: str, backup: bool = True,
               sqlite: bool = False) -> dict:
        if not SLUG_RE.fullmatch(slug) or db_name != "botsaz_" + slug.replace("-", "_") or db_user != db_name:
            raise ProvisionError("instance and database do not match")
        try:
            container = self._container(slug)
        except docker.errors.NotFound:
            container = None
        running = False
        if container is not None:
            container.reload()
            running = container.status == "running"
            if running:
                container.stop(timeout=15)
        try:
            if container is not None and container.labels.get("platform.storage") == "sqlite":
                sqlite = True
            if sqlite:
                backup_path = self._backup_sqlite(slug, container)
            else:
                backup_path = self._backup(slug, db_name, db_user, db_password) if backup else None
        except BackupError:
            if running:
                container.start()
            raise
        if container is not None:
            container.remove(force=True)
        self._remove_network_quiet(f"fx-{slug}-egress")
        if not sqlite:
            self.drop_db_and_user(db_name, db_user)
        return {"backup_path": backup_path}
