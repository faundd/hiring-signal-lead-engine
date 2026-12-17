"""Business settings the client controls (Airtable table "Settings").

Split of responsibilities:
  * profiles/*.yaml  - technical setup by the developer: roles, keywords, channels,
                       and DEFAULT values of the business settings;
  * Airtable Settings - business numbers the client changes himself, on the dashboard
                       or directly in Airtable: daily target, Senior/Junior thresholds.

If Airtable is unreachable, the YAML defaults are used, so the pipeline never stops
because of a settings problem.
"""
import copy
import logging
import time
from typing import Any, Dict

from . import airtable

log = logging.getLogger(__name__)

# setting name -> path inside the profile dict
KEYS = {
    "daily_target": ("daily_target",),
    "senior_min": ("routing", "senior_min"),
    "junior_min": ("routing", "junior_min"),
    "archive_autofill": ("archive_autofill",),
}
CACHE_SECONDS = 30
_cache: Dict[str, Any] = {"at": 0.0, "values": {}}


class InvalidSettings(ValueError):
    pass


def read_settings(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """{name: {"value": int, "id": record id, "description": str}}; {} if Airtable fails."""
    if not force and time.time() - _cache["at"] < CACHE_SECONDS:
        return _cache["values"]
    try:
        rows = airtable.list_records("Settings", ["Setting", "Value", "Description"])
    except Exception as e:  # network, token, missing table...
        log.warning("Settings: using YAML defaults, Airtable failed: %s", e)
        return {}
    values = {
        r["fields"]["Setting"]: {"value": r["fields"].get("Value"), "id": r["id"],
                                 "description": r["fields"].get("Description", "")}
        for r in rows if r["fields"].get("Setting") in KEYS and r["fields"].get("Value") is not None
    }
    _cache.update(at=time.time(), values=values)
    return values


def apply(profile: Dict[str, Any], settings: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Profile with the client's values on top of the YAML defaults (YAML file is untouched)."""
    merged = copy.deepcopy(profile)
    for name, path in KEYS.items():
        if name not in settings:
            continue
        target = merged
        for key in path[:-1]:
            target = target.setdefault(key, {})
        target[path[-1]] = int(settings[name]["value"])
    return merged


def validate(values: Dict[str, Any], current: Dict[str, int]) -> Dict[str, int]:
    """Checks new values before saving. Returns them as ints or raises InvalidSettings."""
    unknown = set(values) - set(KEYS)
    if unknown:
        raise InvalidSettings(f"Unknown settings: {', '.join(sorted(unknown))}")
    clean = {}
    for name, value in values.items():
        try:
            clean[name] = int(value)
        except (TypeError, ValueError):
            raise InvalidSettings(f"{name} must be a whole number")
    merged = {**current, **clean}
    if not 1 <= merged["daily_target"] <= 1000:
        raise InvalidSettings("daily_target must be between 1 and 1000")
    for name in ("senior_min", "junior_min"):
        if not 0 <= merged[name] <= 100:
            raise InvalidSettings(f"{name} must be between 0 and 100")
    if merged["archive_autofill"] not in (0, 1):
        raise InvalidSettings("archive_autofill must be 0 or 1")
    if merged["junior_min"] >= merged["senior_min"]:
        raise InvalidSettings("junior_min must be lower than senior_min")
    return clean


def current_values(profile: Dict[str, Any]) -> Dict[str, int]:
    effective = apply(profile, read_settings())
    out = {}
    for name, path in KEYS.items():
        value = effective
        for key in path:
            value = value[key]
        out[name] = int(value)
    return out


def save(values: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, int]:
    clean = validate(values, current_values(profile))
    rows = read_settings(force=True)
    missing = [n for n in clean if n not in rows]
    if missing:
        raise InvalidSettings(f"Settings table has no rows for: {', '.join(missing)}")
    airtable.update_records("Settings", [{"id": rows[n]["id"], "fields": {"Value": v}} for n, v in clean.items()])
    _cache["at"] = 0.0  # next read goes to Airtable
    return current_values(profile)
