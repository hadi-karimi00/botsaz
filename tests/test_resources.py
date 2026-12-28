from unittest.mock import Mock

import pytest

from app.provisioner import resources
from app.services.scaling import pressure

SLUG = "u-12345678"


def test_cpu_pressure():
    start = {
        "memory": 256,
        "cpu": 0.5,
        "isolated": True,
        "started": "a",
        "at": 100,
        "cpu_ns": 0,
    }
    sample = dict(start, at=220, used=10, cpu_ns=50_000_000_000)
    assert pressure(start, sample)
    for changes in (
        {"started": "b"},
        {"at": 400},
        {"cpu_ns": 1},
        {"cpu": 0.75},
        {"isolated": False},
    ):
        assert pressure(start, dict(sample, **changes)) is None


def test_docker_limits(monkeypatch):
    driver = Mock()
    c = driver._container.return_value
    c.labels = {"platform.managed": "true", "platform.instance_slug": SLUG}
    c.status = "running"
    mb = resources.MIB
    config = {"Memory": 256 * mb, "NanoCpus": 500_000_000, "PidsLimit": 96}
    c.attrs = {"HostConfig": config, "State": {"StartedAt": "test"}}
    c.stats.return_value = {
        "memory_stats": {
            "limit": 256 * mb,
            "usage": 210 * mb,
            "stats": {"inactive_file": 100 * mb},
        },
        "cpu_stats": {"cpu_usage": {"total_usage": 1}},
    }
    assert resources.sample(driver, SLUG)["used"] == 110
    with pytest.raises(resources.ProvisionError):
        resources.increase(driver, SLUG, 512)
    monkeypatch.setattr(resources, "available_mb", lambda: 580)
    assert resources.increase(driver, SLUG, 384)["blocked"] == "capacity"
    post = driver.client.api._post_json
    post.assert_not_called()
    monkeypatch.setattr(resources, "available_mb", lambda: 2000)
    with pytest.raises(resources.ProvisionError):
        resources.increase(driver, SLUG, 384)  # Docker did not change the limits
    c.reload.side_effect = lambda: config.update(post.call_args.kwargs["data"])
    result = resources.increase(driver, SLUG, 384)
    assert result["after"] == {"memory": 384, "cpu": 0.75, "pids": 96}
    assert config["MemorySwap"] == 384 * mb
    c.labels["platform.managed"] = "false"
    with pytest.raises(resources.ProvisionError):
        resources.increase(driver, SLUG, 512)
