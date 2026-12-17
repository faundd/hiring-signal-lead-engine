"""Minimal Airtable REST client (read/update), used by settings and the dashboard."""
import json
import os
import urllib.parse
import urllib.request
from typing import Dict, List, Optional

API = "https://api.airtable.com/v0"


def _headers() -> Dict[str, str]:
    token = os.getenv("AIRTABLE_TOKEN")
    if not token:
        raise RuntimeError("AIRTABLE_TOKEN is not set")
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _base() -> str:
    base = os.getenv("AIRTABLE_BASE_ID")
    if not base:
        raise RuntimeError("AIRTABLE_BASE_ID is not set")
    return base


def _call(method: str, url: str, body: Optional[dict] = None) -> dict:
    req = urllib.request.Request(url, method=method, headers=_headers(),
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def list_records(table: str, fields: Optional[List[str]] = None, formula: Optional[str] = None,
                 sort_field: Optional[str] = None, descending: bool = True,
                 max_records: Optional[int] = None) -> List[dict]:
    """All matching records (follows Airtable pagination)."""
    params = [("pageSize", "100")]
    params += [("fields[]", f) for f in fields or []]
    if formula:
        params.append(("filterByFormula", formula))
    if sort_field:
        params += [("sort[0][field]", sort_field), ("sort[0][direction]", "desc" if descending else "asc")]
    if max_records:
        params.append(("maxRecords", str(max_records)))
    records, offset = [], None
    while True:
        query = params + ([("offset", offset)] if offset else [])
        page = _call("GET", f"{API}/{_base()}/{urllib.parse.quote(table)}?{urllib.parse.urlencode(query)}")
        records += page["records"]
        offset = page.get("offset")
        if not offset:
            return records


def update_records(table: str, updates: List[dict]) -> None:
    """updates: [{"id": "rec...", "fields": {...}}], max 10 per request (Airtable limit)."""
    for i in range(0, len(updates), 10):
        _call("PATCH", f"{API}/{_base()}/{urllib.parse.quote(table)}", {"records": updates[i:i + 10]})

