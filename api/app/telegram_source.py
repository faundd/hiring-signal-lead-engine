"""Reads public Telegram channels through their web preview: https://t.me/s/<channel>.

No account, no login, no Telegram API keys: this is the same page anyone
sees in a browser. Only public channels work; private groups do not.
"""
import html
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

USER_AGENT = "Mozilla/5.0 (compatible; LeadEngine/0.1)"

# One message block starts with data-post="channel/123"
_POST_SPLIT = re.compile(r'data-post="([^"/]+)/(\d+)"')
_TEXT = re.compile(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_DATE = re.compile(r'<time[^>]*datetime="([^"]+)"')


def clean_text(raw_html: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", raw_html)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]+", " ", text).strip()


def parse_channel_page(page: str) -> List[Dict]:
    """HTML of t.me/s/<channel>  ->  [{id, channel, url, posted_at, text}], oldest first."""
    posts = []
    matches = list(_POST_SPLIT.finditer(page))
    for i, m in enumerate(matches):
        channel, post_id = m.group(1), int(m.group(2))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(page)
        block = page[m.end():end]
        text_match = _TEXT.search(block)
        if not text_match:
            continue  # photo/video without caption, polls, etc.
        date_match = _DATE.search(block)
        posts.append({
            "id": post_id,
            "channel": channel,
            "url": f"https://t.me/{channel}/{post_id}",
            "posted_at": date_match.group(1) if date_match else None,
            "text": clean_text(text_match.group(1)),
        })
    return posts


def fetch_channel(channel: str, timeout: int = 15) -> str:
    req = urllib.request.Request(f"https://t.me/s/{channel}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def recent_posts(channels: List[str], hours: int, min_length: int = 40,
                 now: Optional[datetime] = None) -> Dict:
    """Posts from the last `hours` hours of every channel.

    A failing channel does not break the run: it is reported in `errors`.
    Very short posts (stickers, "+1", links only) are dropped.
    """
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=hours)
    result, errors = [], []
    for channel in channels:
        try:
            posts = parse_channel_page(fetch_channel(channel))
        except Exception as e:  # network error, channel renamed, ...
            errors.append({"channel": channel, "error": str(e)})
            continue
        for p in posts:
            if p["posted_at"] and datetime.fromisoformat(p["posted_at"]) < since:
                continue
            if len(p["text"]) < min_length:
                continue
            result.append(p)
    return {"posts": result, "errors": errors, "since": since.isoformat()}
