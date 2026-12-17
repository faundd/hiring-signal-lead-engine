from datetime import datetime, timezone
from unittest.mock import patch

from app import telegram_buttons, telegram_source
from app.models import Lead
from app.scoring import annual_salary

PAGE = """
<div class="tgme_widget_message" data-post="rabota_test/101">
  <div class="tgme_widget_message_text js-message_text" dir="auto">Нужны 3 водителя CDL<br/>Чикаго, $0.65/миля &amp; бонусы. Звонить 312-555-0199</div>
  <a class="tgme_widget_message_date"><time datetime="2026-12-16T10:00:00+00:00">10:00</time></a>
</div>
<div class="tgme_widget_message" data-post="rabota_test/102">
  <div class="tgme_widget_message_photo"></div>
  <a class="tgme_widget_message_date"><time datetime="2026-12-16T11:00:00+00:00">11:00</time></a>
</div>
<div class="tgme_widget_message" data-post="rabota_test/103">
  <div class="tgme_widget_message_text" dir="auto">+1</div>
  <a class="tgme_widget_message_date"><time datetime="2026-12-16T12:00:00+00:00">12:00</time></a>
</div>
<div class="tgme_widget_message" data-post="rabota_test/90">
  <div class="tgme_widget_message_text" dir="auto">Старая вакансия: ищем механика в автосервис, звоните</div>
  <a class="tgme_widget_message_date"><time datetime="2026-12-01T09:00:00+00:00">09:00</time></a>
</div>
"""


def test_parse_skips_posts_without_text_and_cleans_html():
    posts = telegram_source.parse_channel_page(PAGE)
    assert [p["id"] for p in posts] == [101, 103, 90]
    first = posts[0]
    assert first["url"] == "https://t.me/rabota_test/101"
    assert first["text"] == "Нужны 3 водителя CDL\nЧикаго, $0.65/миля & бонусы. Звонить 312-555-0199"


def test_recent_posts_filters_old_and_short_and_reports_errors():
    def fake_fetch(channel, timeout=15):
        if channel == "broken":
            raise OSError("404")
        return PAGE

    now = datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc)
    with patch.object(telegram_source, "fetch_channel", fake_fetch):
        out = telegram_source.recent_posts(["rabota_test", "broken"], hours=48, now=now)
    assert [p["id"] for p in out["posts"]] == [101]   # 103 too short, 90 too old
    assert out["errors"][0]["channel"] == "broken"


def test_cents_per_mile_is_annualized():
    lead = Lead(source="t", title="CDL", salary_min=0.6, salary_max=0.7, salary_period="mile")
    assert annual_salary(lead) == 81250


def test_button_press_is_simplified():
    update = {"update_id": 5, "callback_query": {
        "id": "q1", "data": "take:recABC", "from": {"username": "ivan"},
        "message": {"message_id": 77, "chat": {"id": -100}, "text": "card"}}}
    assert telegram_buttons.simplify(update) == {
        "query_id": "q1", "action": "take", "record_id": "recABC", "user": "@ivan",
        "chat_id": -100, "message_id": 77, "message_text": "card"}
