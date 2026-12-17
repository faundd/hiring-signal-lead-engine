"""Creates the n8n credentials the Lead Engine workflows use (skips existing ones).

Writes the created ids to n8n/credentials.local.json (git-ignored),
which deploy_workflows.py uses to wire nodes to credentials.
"""
import json
import os

from n8n_api import ROOT, list_all, n8n

WANTED = {
    "Lead Engine · Airtable": ("airtableTokenApi", {"accessToken": os.environ["AIRTABLE_TOKEN"]}),
    "Lead Engine · Telegram bot": ("telegramApi", {
        "accessToken": os.environ["TELEGRAM_BOT_TOKEN"], "baseUrl": "https://api.telegram.org"}),
    "Lead Engine · Gemini key": ("httpQueryAuth", {"name": "key", "value": os.environ["GEMINI_API_KEY"]}),
    "Lead Engine · Adzuna key": ("httpQueryAuth", {"name": "app_key", "value": os.environ["ADZUNA_APP_KEY"]}),
}

existing = {c["name"]: c for c in list_all("/credentials")}
ids = {}
for name, (ctype, data) in WANTED.items():
    if name in existing:
        ids[name] = existing[name]["id"]
        print(f"skip   {name}")
        continue
    created = n8n("POST", "/credentials", {"name": name, "type": ctype, "data": data})
    ids[name] = created["id"]
    print(f"create {name} -> {created['id']}")

out = ROOT / "n8n" / "credentials.local.json"
out.write_text(json.dumps(ids, indent=2))
print(f"saved ids to {out.relative_to(ROOT)}")
