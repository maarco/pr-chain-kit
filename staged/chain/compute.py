"""Compute price table helpers for per-stage estimates."""
import math


def _price(value):
    if type(value) not in (int, float) or value < 0:
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def estimate(instance_type, seconds, storage_gb, rates):
    """Return instance and storage estimates; any missing price or usage stays unknown."""
    instances = rates.get("instances", {}) if isinstance(rates, dict) else {}
    instance = instances.get(instance_type, {}) if isinstance(instances, dict) else {}
    hourly = _price(instance.get("hourly_usd")) if isinstance(instance, dict) else None
    storage_rate = _price(rates.get("storage_usd_per_gb_hour")) if isinstance(rates, dict) else None
    duration = _price(seconds)
    storage = _price(storage_gb)
    if hourly is None or storage_rate is None or duration is None or storage is None:
        return {"instance_usd": None, "storage_usd": None, "compute_usd": None}
    instance_cost = hourly * duration / 3600
    storage_cost = storage_rate * storage * duration / 3600
    if not math.isfinite(instance_cost) or not math.isfinite(storage_cost):
        return {"instance_usd": None, "storage_usd": None, "compute_usd": None}
    total = instance_cost + storage_cost
    if not math.isfinite(total):
        return {"instance_usd": None, "storage_usd": None, "compute_usd": None}
    return {"instance_usd": round(instance_cost, 6), "storage_usd": round(storage_cost, 6),
            "compute_usd": round(total, 6)}
