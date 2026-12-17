"""HTTP API of the Lead Engine.

n8n calls it to read sources, score leads and collect button presses;
the dashboard (web/index.html, served at "/") calls it for data, settings and actions.

Run locally:  uvicorn app.main:app --reload --port 8000
Docs:         http://localhost:8000/docs
"""
import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse

from . import ai, airtable, settings
from .models import ScoreRequest, ScoreResponse
from .profiles import ProfileNotFound, list_profiles, load_profile
from .scoring import score_batch
from .telegram_buttons import private_chats, pull_button_presses
from .telegram_source import recent_posts

app = FastAPI(title="Hiring Signal Lead Engine API", version="0.2.0")

WEB_DIR = Path(os.getenv("WEB_DIR", Path(__file__).resolve().parents[2] / "web"))
N8N_WEBHOOKS = os.getenv("N8N_WEBHOOK_BASE", "http://host.docker.internal:5678/webhook")
ACTIONS = {"telegram": "lead-engine/telegram", "adzuna": "lead-engine/adzuna", "report": "lead-engine/report",
           "archive": "lead-engine/archive"}
# Archive leads that can still be handed to juniors: real contact, never handed out, not an agency.
ARCHIVE_POOL = ("AND({Tier}='archive', {Status}='New', {Sent from archive}=BLANK(), "
                "OR({Phone}!='', {Telegram}!='', {Email}!=''), NOT(FIND('Excluded', {Reasons})))")
TODAY_KYIV = ("DATETIME_FORMAT(SET_TIMEZONE({%s}, 'Europe/Kyiv'), 'YYYY-MM-DD') = "
              "DATETIME_FORMAT(SET_TIMEZONE(NOW(), 'Europe/Kyiv'), 'YYYY-MM-DD')")


def effective_profile(name: str) -> Dict[str, Any]:
    """YAML profile + the client's business settings from Airtable."""
    try:
        return settings.apply(load_profile(name), settings.read_settings())
    except ProfileNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


# ---------------------------------------------------------------- for n8n

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/profiles")
def profiles():
    return {"profiles": list_profiles()}


@app.get("/profiles/{name}")
def profile_detail(name: str):
    """n8n reads roles, channels and the daily target from here."""
    return effective_profile(name)


@app.post("/score", response_model=ScoreResponse)
def score(request: ScoreRequest):
    scored = score_batch(request.leads, effective_profile(request.profile), request.history)
    return ScoreResponse(profile=request.profile, received=len(request.leads),
                         unique_companies=len(scored), leads=scored)


@app.get("/sources/telegram")
def telegram_posts(profile: str = "recruiting", hours: int = 48, channels: Optional[str] = None):
    """Fresh posts from the profile's Telegram channels (or ?channels=a,b)."""
    if channels:
        names = [c.strip().lstrip("@") for c in channels.split(",") if c.strip()]
    else:
        names = effective_profile(profile)["sources"]["telegram_channels"]
    return {**recent_posts(names, hours), "channels": len(names)}


@app.post("/ai/generate")
def ai_generate(body: Dict[str, Any] = Body(...)):
    """Gemini call with retries and model fallback (see ai.py). Same request/answer format as Gemini."""
    try:
        return ai.generate(body)
    except ai.AIUnavailable as e:
        raise HTTPException(status_code=503, detail=f"All AI models are unavailable: {e}")


@app.get("/telegram/button-presses")
def button_presses():
    """New 'Take' / 'Not relevant' presses from the sales groups (polled by n8n)."""
    return {"presses": pull_button_presses()}


@app.get("/telegram/private-chats")
def telegram_private_chats():
    """Who pressed Start in a private chat with the bot (used to set up error alerts).

    Read-only on purpose: it must not pull updates itself, otherwise it would
    steal button presses from the n8n workflow (a real bug we hit in testing).
    """
    return {"chats": private_chats}


# ---------------------------------------------------------- for the dashboard

@app.get("/")
def dashboard():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/settings")
def get_settings(profile: str = "recruiting"):
    try:
        base = load_profile(profile)
    except ProfileNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"values": settings.current_values(base),
            "source": "airtable" if settings.read_settings() else "yaml defaults"}


@app.put("/settings")
def put_settings(values: Dict[str, Any] = Body(...), profile: str = "recruiting"):
    try:
        return {"values": settings.save(values, load_profile(profile))}
    except settings.InvalidSettings as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ProfileNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/dashboard/data")
def dashboard_data(profile: str = "recruiting"):
    """Everything the dashboard shows, in one request."""
    prof = effective_profile(profile)
    try:
        leads = airtable.list_records(
            "Leads", ["Company", "Score", "Tier", "Status", "Matched role", "Location", "Phone",
                      "Telegram", "Email", "Source", "Source URL", "First seen", "Times seen",
                      "Assigned to", "AI summary", "Post URLs", "Channels", "Posts count",
                      "Channels count", "Sent from archive", "Titles", "Language"],
            sort_field="First seen", max_records=200)
        runs_today = airtable.list_records(
            "Runs", ["New posts", "Job posts", "Agencies", "Without contact", "Archived",
                     "Leads created", "Leads updated", "Errors"], formula=TODAY_KYIV % "Started at")
        today_leads = airtable.list_records("Leads", ["Tier"], formula=f"AND({TODAY_KYIV % 'First seen'}, {{Sent from archive}}=BLANK())")
        archive_left = airtable.list_records("Leads", ["Tier"], formula=ARCHIVE_POOL)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Airtable is unavailable: {e}")

    def total(field):
        return sum(r["fields"].get(field, 0) for r in runs_today)

    tiers = [r["fields"].get("Tier") for r in today_leads]
    new_leads = sum(t in ("senior", "junior") for t in tiers)
    return {
        "profile": profile,
        "settings": settings.current_values(load_profile(profile)),
        "today": {
            "target": prof["daily_target"],
            "new_leads": new_leads,
            "senior": tiers.count("senior"),
            "junior": tiers.count("junior"),
            "runs": len(runs_today),
            "archive_available": len(archive_left),
            "runs_with_errors": sum(1 for r in runs_today if r["fields"].get("Errors")),
            "funnel": {k: total(k) for k in ("New posts", "Job posts", "Agencies",
                                             "Without contact", "Archived", "Leads updated")},
        },
        "channels": len(prof["sources"]["telegram_channels"]),
        "leads": [{"id": r["id"], **r["fields"]} for r in leads],
    }


@app.post("/actions/{name}")
def run_action(name: str, count: int = 10):
    """Dashboard buttons: start a collector or send the daily report (via n8n webhooks)."""
    if name not in ACTIONS:
        raise HTTPException(status_code=404, detail=f"Unknown action. Available: {', '.join(ACTIONS)}")
    req = urllib.request.Request(f"{N8N_WEBHOOKS}/{ACTIONS[name]}", method="POST",
                                 data=json.dumps({"count": count}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"n8n did not accept the request: {e}")
    return {"started": name}
