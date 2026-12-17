"""Small helper around the n8n public API, used by the setup scripts.

Reads N8N_API_KEY (and other secrets) from .env, so no key ever lands in git.
"""
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for line in (ROOT / ".env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

N8N_URL = os.getenv("N8N_URL", "http://localhost:5678")


def n8n(method, path, body=None):
    req = urllib.request.Request(
        f"{N8N_URL}/api/v1{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-N8N-API-KEY": os.environ["N8N_API_KEY"], "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:500]}")


def list_all(path):
    items, cursor = [], None
    while True:
        page = n8n("GET", f"{path}?limit=100" + (f"&cursor={cursor}" if cursor else ""))
        items += page["data"]
        cursor = page.get("nextCursor")
        if not cursor:
            return items
