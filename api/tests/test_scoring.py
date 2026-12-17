from fastapi.testclient import TestClient

from app.main import app
from app.models import Lead
from app.profiles import load_profile
from app.scoring import aggregate, annual_salary, dedupe_key, score_batch

PROFILE = load_profile("recruiting")
client = TestClient(app)


def make(**kw) -> Lead:
    data = {"source": "test", "title": "CDL truck driver"}
    data.update(kw)
    return Lead(**data)


# ---------- helpers ----------

def test_hourly_salary_is_annualized():
    assert annual_salary(make(salary_min=25, salary_max=35, salary_period="hour")) == 62400


def test_same_phone_in_different_formats_is_one_company():
    a = make(contact_phone="+1 (312) 555-0199")
    b = make(contact_phone="312.555.0199")
    assert dedupe_key(a) == dedupe_key(b) == "phone:3125550199"


def test_company_suffix_is_ignored_in_key():
    assert dedupe_key(make(company="Best Trucking LLC")) == dedupe_key(make(company="best trucking"))


def test_aggregate_merges_vacancies_of_one_company():
    leads = [
        make(company="Acme Freight", title="CDL driver"),
        make(company="Acme Freight", title="Diesel mechanic"),
        make(company="Other Co", title="Cleaner"),
    ]
    groups = aggregate(leads)
    assert len(groups) == 2
    assert groups[0].lead.open_positions == 2
    assert groups[0].titles == ["CDL driver", "Diesel mechanic"]


# ---------- scoring ----------

def test_hot_lead_goes_to_senior():
    lead = make(
        title="URGENT: CDL Class A truck driver",
        salary_min=80000,
        open_positions=5,
        times_seen=3,
        contact_phone="312-555-0199",
    )
    result = score_batch([lead], PROFILE)[0]
    assert result.score == 100
    assert result.tier == "senior"
    assert result.matched_role == "CDL truck driver"


def test_weak_lead_goes_to_junior():
    lead = make(title="Cleaner", contact_email="boss@clean.example")
    result = score_batch([lead], PROFILE)[0]
    # role 21 + volume 5 + salary 5 (unknown) + contact 10
    assert result.score == 41
    assert result.tier == "junior"


def test_role_outside_main_list_gets_low_weight_not_archive():
    lead = make(title="Barber", contact_phone="3125550199")
    result = score_batch([lead], PROFILE)[0]
    assert result.matched_role == "Other: Barber"
    assert result.breakdown["role"] == 10          # 35 * 0.3
    assert result.tier == "junior"                 # 10 + 5 + 5 + 10 = 30


def test_without_other_weight_unknown_role_is_archived():
    profile = {**PROFILE, "other_roles_weight": 0}
    lead = make(title="Registered nurse", salary_min=120000, open_positions=10, contact_phone="3125550199")
    result = score_batch([lead], profile)[0]
    assert result.matched_role is None
    assert result.tier == "archive"


def test_reasons_explain_every_part():
    result = score_batch([make()], PROFILE)[0]
    assert set(result.breakdown) == {"role", "volume", "salary", "urgency", "pain", "contact"}
    assert len(result.reasons) == 6


def test_results_sorted_by_score():
    leads = [make(title="Cleaner", company="A"), make(title="CDL driver", company="B", open_positions=5)]
    scores = [r.score for r in score_batch(leads, PROFILE)]
    assert scores == sorted(scores, reverse=True)


def test_other_profile_scores_differently():
    lead = make(title="Dispatcher", company="Acme", contact_phone="3125550199")
    assert score_batch([lead], PROFILE)[0].matched_role == "Other: Dispatcher"
    other = score_batch([lead], load_profile("automation_agency"))[0]
    assert other.matched_role == "Dispatcher"


# ---------- HTTP API ----------

def test_api_score_endpoint():
    resp = client.post("/score", json={"profile": "recruiting", "leads": [{"source": "adzuna", "title": "Warehouse worker"}]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["unique_companies"] == 1
    assert body["leads"][0]["matched_role"] == "Warehouse worker"


def test_api_unknown_profile_returns_404():
    resp = client.post("/score", json={"profile": "nope", "leads": []})
    assert resp.status_code == 404


# ---------- history from the CRM ----------

def test_history_marks_repost_and_raises_score():
    lead = make(contact_phone="312-555-0199")
    first = score_batch([lead], PROFILE)[0]
    again = score_batch([make(contact_phone="312-555-0199")], PROFILE, {"phone:3125550199": 2})[0]
    assert again.times_seen == 3
    assert again.breakdown["pain"] == 10
    assert again.score == first.score + 10


def test_api_accepts_history():
    resp = client.post("/score", json={
        "leads": [{"source": "telegram:@x", "title": "Warehouse worker", "contact_phone": "3125550199"}],
        "history": {"phone:3125550199": 1},
    })
    assert resp.json()["leads"][0]["times_seen"] == 2


def test_api_profile_detail_lists_sources():
    body = client.get("/profiles/recruiting").json()
    assert "rabota_chicago" in body["sources"]["telegram_channels"]
    assert body["routing"]["senior_min"] == 60


def test_staffing_agency_and_enterprise_are_archived():
    for company in ["Best Staffing LLC", "Amazon Logistics"]:
        r = score_batch([make(company=company, open_positions=5, contact_phone="3125550199")], PROFILE)[0]
        assert r.tier == "archive"
        assert r.reasons[0].startswith("Excluded")


def test_exclusion_matches_whole_words_only():
    # "ups" must not match "Upstate Trucking"
    r = score_batch([make(company="Upstate Trucking", open_positions=5, contact_phone="3125550199")], PROFILE)[0]
    assert r.tier == "senior"


def test_keyword_must_start_a_word():
    # real bug from the first run: "трак" was found inside "контракт"
    lead = make(title="Sales agent", raw_text="Работа по контракту, продажи софта автомастерским")
    assert score_batch([lead], PROFILE)[0].matched_role == "Other: Sales agent"  # not "CDL truck driver"


def test_russian_stem_still_matches_word_forms():
    lead = make(title="Рабочий", raw_text="Ищем строителей на объект в Чикаго")
    assert score_batch([lead], PROFILE)[0].matched_role == "Construction worker"


def test_lead_without_direct_contact_is_not_saved():
    # Adzuna vacancies have no contacts at all; a website alone is not enough
    for lead in [make(open_positions=20), make(website="https://acme.example")]:
        assert score_batch([lead], PROFILE)[0].tier == "no_contact"


def test_same_company_in_two_channels_keeps_both_posts():
    a = make(source="telegram:@a", source_url="https://t.me/a/1", contact_phone="3125550199")
    b = make(source="telegram:@b", source_url="https://t.me/b/7", contact_phone="(312) 555-0199")
    r = score_batch([a, b], PROFILE, {"phone:3125550199": 1})[0]
    assert r.source_urls == ["https://t.me/a/1", "https://t.me/b/7"]
    assert r.sources == ["telegram:@a", "telegram:@b"]
    assert r.times_seen == 3       # 1 known + 2 new posts


def test_language_is_detected_from_post_text():
    en = make(title="CDL driver", raw_text="Hiring CDL A driver, $1,800/week, call 312-555-0199")
    ru = make(title="CDL driver", raw_text="Требуется водитель CDL A, $1800 в неделю, звоните 312-555-0199")
    assert score_batch([en], PROFILE)[0].language == "en"
    assert score_batch([ru], PROFILE)[0].language == "ru"
