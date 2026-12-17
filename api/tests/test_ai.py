import urllib.error

import pytest

from app import ai

OK = {"candidates": [{"content": {"parts": [{"text": "[]"}]}}]}


def http_error(code):
    return urllib.error.HTTPError("url", code, "err", {}, None)


def test_retries_then_succeeds_on_same_model(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "m1,m2")
    calls = []

    def post(model, body):
        calls.append(model)
        if len(calls) < 3:
            raise http_error(503)
        return dict(OK)

    out = ai.generate({}, post=post, sleep=lambda s: None)
    assert calls == ["m1", "m1", "m1"]
    assert out["model"] == "m1"


def test_falls_back_to_next_model(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "m1,m2")
    calls = []

    def post(model, body):
        calls.append(model)
        if model == "m1":
            raise http_error(503)
        return dict(OK)

    out = ai.generate({}, post=post, sleep=lambda s: None)
    assert calls == ["m1", "m1", "m1", "m2"]
    assert out["model"] == "m2"


def test_retired_model_is_skipped_without_retries(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "old,new")
    calls = []

    def post(model, body):
        calls.append(model)
        if model == "old":
            raise http_error(404)
        return dict(OK)

    assert ai.generate({}, post=post, sleep=lambda s: None)["model"] == "new"
    assert calls == ["old", "new"]


def test_all_models_down_raises_with_details(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "m1,m2")

    def post(model, body):
        raise http_error(503)

    with pytest.raises(ai.AIUnavailable) as e:
        ai.generate({}, post=post, sleep=lambda s: None)
    assert len(e.value.errors) == 6
