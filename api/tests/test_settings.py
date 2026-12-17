import pytest

from app import settings
from app.profiles import load_profile

PROFILE = load_profile("recruiting")


def test_client_values_override_yaml_without_touching_it():
    merged = settings.apply(PROFILE, {"daily_target": {"value": 40}, "senior_min": {"value": 75}})
    assert merged["daily_target"] == 40
    assert merged["routing"]["senior_min"] == 75
    assert merged["routing"]["junior_min"] == PROFILE["routing"]["junior_min"]
    assert PROFILE["daily_target"] == 15  # original profile unchanged


def test_airtable_down_falls_back_to_yaml(monkeypatch):
    def boom(*a, **kw):
        raise OSError("no network")
    monkeypatch.setattr(settings.airtable, "list_records", boom)
    settings._cache["at"] = 0
    assert settings.read_settings(force=True) == {}
    assert settings.apply(PROFILE, {})["daily_target"] == 15


CURRENT = {"daily_target": 15, "senior_min": 60, "junior_min": 30, "archive_autofill": 1}


@pytest.mark.parametrize("values, error", [
    ({"daily_target": 0}, "between 1 and 1000"),
    ({"daily_target": "abc"}, "whole number"),
    ({"senior_min": 101}, "between 0 and 100"),
    ({"junior_min": 70}, "lower than senior_min"),
    ({"color": 1}, "Unknown"),
    ({"archive_autofill": 2}, "0 or 1"),
])
def test_invalid_values_are_rejected(values, error):
    with pytest.raises(settings.InvalidSettings, match=error):
        settings.validate(values, CURRENT)


def test_valid_values_become_ints():
    assert settings.validate({"daily_target": "25", "senior_min": 70}, CURRENT) == {"daily_target": 25, "senior_min": 70}
