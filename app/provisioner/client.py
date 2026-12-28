"""Async client for the provisioner internal API (bot/worker side)."""
import httpx

from app.core.config import get_settings


class ProvisionerError(Exception):
    def __init__(self, message: str, stage: str | None = None):
        super().__init__(message)
        self.stage = stage


class ProvisionerClient:
    def __init__(self) -> None:
        s = get_settings()
        self.base = s.provisioner_url.rstrip("/")
        self.headers = {"X-API-Key": s.provisioner_api_key}

    async def _req(self, method: str, path: str, **kw) -> dict:
        async with httpx.AsyncClient(timeout=150 if method == "DELETE" else 60) as client:
            try:
                resp = await client.request(method, self.base + path, headers=self.headers, **kw)
            except httpx.HTTPError as exc:
                raise ProvisionerError("ارتباط با سرویس مدیریت برقرار نشد.") from exc
            if method == "DELETE" and resp.status_code >= 400:
                try:
                    detail = resp.json().get("detail")
                except (ValueError, AttributeError):
                    detail = None
                if detail == "backup_failed":
                    raise ProvisionerError("تهیهٔ بکاپ دیتابیس ممکن نشد. حذف انجام نشد. دوباره تلاش کن یا با پشتیبانی تماس بگیر.", stage="backup")
                raise ProvisionerError("حذف کامل نشد. وضعیت ربات را بررسی کن یا با پشتیبانی تماس بگیر.", stage="delete")
            if resp.status_code >= 400:
                raise ProvisionerError(f"provisioner {method} {path} -> {resp.status_code}",
                                       stage="missing" if resp.status_code == 404 else None)
            return resp.json()

    async def readiness(self):
        return await self._req("GET", "/ready", timeout=7)

    async def start_provision(self, payload: dict) -> str:
        data = await self._req("POST", "/jobs/provision", json=payload)
        return data["job_id"]

    async def get_job(self, job_id: str) -> dict:
        return await self._req("GET", f"/jobs/{job_id}")

    async def status(self, slug: str) -> str:
        result = await self._req("GET", f"/instances/{slug}/status", timeout=5)
        return result["status"]

    async def exists(self, slug: str) -> bool:
        return (await self._req("GET", f"/instances/{slug}/exists"))["exists"]

    async def stop(self, slug: str) -> None:
        await self._req("POST", f"/instances/{slug}/stop")

    async def start(self, slug: str) -> None:
        await self._req("POST", f"/instances/{slug}/start")

    async def restart(self, slug: str) -> None:
        await self._req("POST", f"/instances/{slug}/restart")

    async def delete(self, slug: str, db_name: str, db_user: str, db_password: str, backup: bool = True, sqlite: bool = False) -> dict:
        return await self._req("DELETE", f"/instances/{slug}", json={
            "db_name": db_name, "db_user": db_user, "db_password": db_password, "backup": backup, "sqlite": sqlite,
        })

    async def logs(self, slug: str, tail: int = 100) -> str:
        data = await self._req("GET", f"/instances/{slug}/logs", params={"tail": tail})
        return data.get("logs", "")

    async def resources(self, slug: str) -> dict:
        return await self._req("GET", f"/instances/{slug}/resources", timeout=5)

    async def increase(self, slug: str, memory: int) -> dict:
        return await self._req("POST", f"/instances/{slug}/resources/{memory}", timeout=10)
