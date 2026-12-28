"""Per-container ceilings, independent of subscription duration and price."""

# MiB, cores
TIERS = ((256, 0.5), (384, 0.75), (512, 1.0), (768, 1.5), (1024, 2.0))
BASE_MEMORY, BASE_CPU = TIERS[0]
BASE_PIDS = 96
AUTO_MAX = 768


def next_tier(info):
    return next(
        ((mb, cpu) for mb, cpu in TIERS if mb > info["memory"] and cpu > info["cpu"]),
        None,
    )
