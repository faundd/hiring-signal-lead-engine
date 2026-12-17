"""Creates the CRM tables in Airtable (idempotent: existing tables are skipped).

Usage:  python3 scripts/setup_airtable.py      (reads AIRTABLE_TOKEN / AIRTABLE_BASE_ID from .env)

Tables:
  Leads  - one row per company (the CRM itself)
  Posts  - every processed post/vacancy; used to skip already seen posts
           and to count junk / competitor agencies per source
  Runs   - one row per pipeline run (monitoring + dashboard stats)
"""
import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for line in (ROOT / ".env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

TOKEN = os.environ["AIRTABLE_TOKEN"]
BASE = os.environ["AIRTABLE_BASE_ID"]
API = f"https://api.airtable.com/v0/meta/bases/{BASE}/tables"

DT = {"timeZone": "utc", "dateFormat": {"name": "iso"}, "timeFormat": {"name": "24hour"}}


def text(name): return {"name": name, "type": "singleLineText"}
def long(name): return {"name": name, "type": "multilineText"}
def num(name): return {"name": name, "type": "number", "options": {"precision": 0}}
def url(name): return {"name": name, "type": "url"}
def date(name): return {"name": name, "type": "dateTime", "options": DT}
def select(name, *choices): return {"name": name, "type": "singleSelect", "options": {"choices": [{"name": c} for c in choices]}}


TABLES = [
    {
        "name": "Leads",
        "description": "One row per company. Upserted by n8n on 'Dedupe key'.",
        "fields": [
            text("Company"),
            text("Dedupe key"),
            select("Status", "New", "In progress", "Contacted", "Won", "Lost", "Not relevant"),
            select("Tier", "senior", "junior", "archive"),
            num("Score"),
            text("Matched role"),
            long("Titles"),
            num("Open positions"),
            {"name": "Annual salary", "type": "currency", "options": {"precision": 0, "symbol": "$"}},
            text("Location"),
            text("Source"),
            url("Source URL"),
            long("Original text"),
            date("First seen"),
            date("Last seen"),
            num("Times seen"),
            {"name": "Phone", "type": "phoneNumber"},
            text("Telegram"),
            {"name": "Email", "type": "email"},
            url("Website"),
            text("Score breakdown"),
            long("Reasons"),
            long("AI summary"),
            long("Talking point"),
            text("Assigned to"),
            text("Telegram card"),
            text("Profile"),
            long("Post URLs"),
            long("Channels"),
            num("Posts count"),
            num("Channels count"),
            date("Sent from archive"),
            select("Language", "ru", "en"),
        ],
    },
    {
        "name": "Posts",
        "description": "Every processed post. Lets the pipeline skip what it already saw.",
        "fields": [
            url("URL"),
            text("Source"),
            date("Seen at"),
            select("Type", "job", "agency", "ad", "housing", "service", "other"),
            text("Lead key"),
        ],
    },
    {
        "name": "Settings",
        "description": "Business settings the client changes himself (also editable on the dashboard).",
        "fields": [
            text("Setting"),
            num("Value"),
            long("Description"),
        ],
    },
    {
        "name": "Runs",
        "description": "One row per pipeline run.",
        "fields": [
            text("Run"),
            date("Started at"),
            text("Source"),
            num("Posts fetched"),
            num("New posts"),
            num("Job posts"),
            num("Agencies"),
            num("Leads created"),
            num("Leads updated"),
            num("Senior"),
            num("Junior"),
            num("Archived"),
            num("Without contact"),
            long("Errors"),
        ],
    },
]


def call(method, url, body=None):
    req = urllib.request.Request(
        url,
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as r:
        return json.load(r)


current = {t["name"]: t for t in call("GET", API)["tables"]}
existing = set(current)
for table in TABLES:
    if table["name"] in existing:
        have = {f["name"] for f in current[table["name"]]["fields"]}
        for field in table["fields"]:
            if field["name"] not in have:
                call("POST", f"{API}/{current[table['name']]['id']}/fields", field)
                print(f"add    {table['name']}.{field['name']}")
        continue
    created = call("POST", API, table)
    print(f"create {table['name']} -> {created['id']} ({len(created['fields'])} fields)")


# Default business settings (only added when the Settings table is empty).
SETTINGS = [
    ("daily_target", 15, "Сколько новых уникальных лидов (Senior + Junior) нужно в день. Вечерний отчёт сравнивает факт с этой целью."),
    ("senior_min", 60, "Минимальная оценка, с которой лид уходит опытным продажникам (Senior)."),
    ("junior_min", 30, "Минимальная оценка для новичков (Junior). Ниже — архив."),
    ("archive_autofill", 1, "1 = если дневная цель не выполнена, вечером недостающие лиды раздаются джунам из архива. 0 = выключено."),
]
base_url = f"https://api.airtable.com/v0/{BASE}/Settings"
have = {r["fields"].get("Setting") for r in call("GET", base_url)["records"]}
missing = [(k, v, d) for k, v, d in SETTINGS if k not in have]
if missing:
    call("POST", base_url, {"records": [
        {"fields": {"Setting": k, "Value": v, "Description": d}} for k, v, d in missing]})
    print(f"seed   Settings: {', '.join(k for k, _, _ in missing)}")
