"""Collects button presses ("Take" / "Not relevant") from the sales groups.

Why polling instead of a webhook: n8n runs locally without a public HTTPS
address, and Telegram can only push webhooks to a public address. So n8n asks
this endpoint once a minute: "were any buttons pressed?". On a server this
module is replaced by a Telegram webhook trigger in n8n.
"""
import json
import os
import urllib.parse
import urllib.request
from typing import Dict, List

_offset = 0  # id of the next update we have not seen yet (kept in memory)
private_chats: Dict[int, str] = {}  # people who pressed Start in a private chat (for alerts)


def _token() -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    return token


def _get_updates(offset: int) -> List[Dict]:
    params = urllib.parse.urlencode({
        "offset": offset,
        "timeout": 0,
        "allowed_updates": json.dumps(["callback_query", "message"]),
    })
    url = f"https://api.telegram.org/bot{_token()}/getUpdates?{params}"
    with urllib.request.urlopen(url, timeout=15) as r:
        body = json.load(r)
    if not body.get("ok"):
        raise RuntimeError(f"Telegram error: {body}")
    return body["result"]


def simplify(update: Dict) -> Dict:
    """Raw Telegram update -> the few fields the workflow needs."""
    q = update["callback_query"]
    user = q.get("from", {})
    action, _, record_id = q.get("data", "").partition(":")
    msg = q.get("message", {})
    return {
        "query_id": q["id"],
        "action": action,          # take | skip
        "record_id": record_id,    # Airtable record id of the lead
        "user": "@" + user["username"] if user.get("username") else user.get("first_name", "unknown"),
        "chat_id": msg.get("chat", {}).get("id"),
        "message_id": msg.get("message_id"),
        "message_text": msg.get("text", ""),
    }


def pull_button_presses() -> List[Dict]:
    """Returns new presses and confirms them to Telegram, so each comes only once."""
    global _offset
    updates = _get_updates(_offset)
    if updates:
        _offset = updates[-1]["update_id"] + 1
        _get_updates(_offset)  # confirm: Telegram drops everything before the offset
    for u in updates:
        chat = u.get("message", {}).get("chat", {})
        if chat.get("type") == "private":
            private_chats[chat["id"]] = chat.get("username") or chat.get("first_name", "")
    return [simplify(u) for u in updates if "callback_query" in u]
