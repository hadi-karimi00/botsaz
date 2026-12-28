"""Authenticated provisioner operations. Docker is authoritative for live limits."""

from pathlib import Path
from threading import Lock
from time import time

from app.core.resources import next_tier
from app.provisioner.driver import SLUG_RE, ProvisionError

MIB = 1024**2
_resize_lock = Lock()


def _managed(driver, slug):
    if not SLUG_RE.fullmatch(slug):
        raise ProvisionError("invalid instance")
    container = driver._container(slug)
    if (
        container.labels.get("platform.managed") != "true"
        or container.labels.get("platform.instance_slug") != slug
        or container.status not in ("running", "exited")
    ):
        raise ProvisionError("not an eligible managed instance")
    return container


def limits(container):
    config = container.attrs["HostConfig"]
    memory = config["Memory"]
    cpu = config["NanoCpus"]
    if memory <= 0 or cpu <= 0 or memory % MIB:
        raise ProvisionError("unsupported limits")
    return {"memory": memory // MIB, "cpu": cpu / 1e9, "pids": config.get("PidsLimit")}


def sample(driver, slug):
    container = _managed(driver, slug)
    if container.status == "exited":
        return dict(
            limits(container), stopped=True, used=0, processes=0, isolated=False
        )
    stats = container.stats(stream=False, one_shot=True)
    mem = stats["memory_stats"]
    cache = mem.get("stats", {})
    inactive = cache.get("inactive_file", cache.get("total_inactive_file", 0))
    return dict(
        limits(container),
        isolated=mem.get("limit") == container.attrs["HostConfig"]["Memory"],
        used=round(max(0, mem["usage"] - inactive) / MIB, 1),
        cpu_ns=stats["cpu_stats"]["cpu_usage"]["total_usage"],
        started=container.attrs["State"]["StartedAt"],
        at=time(),
        processes=stats.get("pids_stats", {}).get("current", 0),
    )


def available_mb():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    raise ProvisionError("unknown host capacity")


def increase(driver, slug, expected):
    with _resize_lock:
        container = _managed(driver, slug)
        before = limits(container)
        tier = next_tier(before)
        if not tier or tier[0] != expected:
            raise ProvisionError("stale resource tier")
        memory, cpu = tier
        if available_mb() < 512 + memory - before["memory"]:
            return {"blocked": "capacity"}
        # docker-py update_container lacks NanoCpus. CpuQuota conflicts with it.
        api = driver.client.api
        response = api._post_json(
            api._url("/containers/{0}/update", container.id),
            data={
                "Memory": memory * MIB,
                "MemorySwap": memory * MIB,
                "NanoCpus": int(cpu * 1e9),
            },
        )
        api._raise_for_status(response)
        container.reload()
        after = limits(container)
        if after["memory"] != memory or after["cpu"] != cpu:
            raise ProvisionError("limits not applied")
        return {"before": before, "after": after}
