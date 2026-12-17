"""Deletes ALL records from Leads, Posts and Runs (keeps tables and fields).

Used to start a clean demo. Irreversible: run only on test data.
"""
import json
import os
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for line in (ROOT / ".env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
T, B = os.environ["AIRTABLE_TOKEN"], os.environ["AIRTABLE_BASE_ID"]


def call(method, url):
    req = urllib.request.Request(url, method=method, headers={"Authorization": f"Bearer {T}"})
    return json.load(urllib.request.urlopen(req))


for table in ["Leads", "Posts", "Runs"]:
    ids, offset = [], None
    while True:
        d = call("GET", f"https://api.airtable.com/v0/{B}/{table}?pageSize=100" + (f"&offset={offset}" if offset else ""))
        ids += [r["id"] for r in d["records"]]
        offset = d.get("offset")
        if not offset:
            break
    for i in range(0, len(ids), 10):
        q = "&".join("records%5B%5D=" + x for x in ids[i:i + 10])
        call("DELETE", f"https://api.airtable.com/v0/{B}/{table}?{q}")
        time.sleep(0.22)  # Airtable: max 5 requests per second
    print(f"{table}: deleted {len(ids)}")
