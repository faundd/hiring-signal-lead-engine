"""Lead scoring: how much money is in this lead for us?

Score is 0..100 and is the sum of six parts:

    role      0..35  can our talent pool fill this role? (profile role weight)
    volume    0..20  how many people the company needs (each hire = a fee)
    salary    0..15  higher salary usually means a higher fee
    urgency   0..10  "urgent", "ASAP", "срочно" in the post
    pain      0..10  the company keeps re-posting = free hiring is not working
    contact   0..10  can we reach the decision maker directly?

Every part also adds a human-readable reason, so a sales rep sees *why*.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from .models import Lead, ScoredLead

# How many units of each pay period are in a year.
# "mile": trucking pays cents per mile (CPM); a full-time OTR driver
# runs about 2,500 miles a week, ~50 weeks a year.
PERIODS_PER_YEAR = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1, "mile": 125_000}


# ---------- small helpers ----------

def slug(text: str) -> str:
    """'Best Trucking, LLC' -> 'best-trucking'"""
    text = text.lower()
    text = re.sub(r"\b(llc|inc|corp|co|ltd)\b\.?", "", text)
    return re.sub(r"[^a-z0-9а-яё]+", "-", text).strip("-")


def phone_digits(phone: str) -> str:
    """Keeps the last 10 digits, so '+1 (312) 555-0199' == '312-555-0199'."""
    return re.sub(r"\D", "", phone)[-10:]


def dedupe_key(lead: Lead) -> str:
    """One key per company. The phone is the most reliable id in Telegram posts."""
    if lead.contact_phone and len(phone_digits(lead.contact_phone)) >= 7:
        return f"phone:{phone_digits(lead.contact_phone)}"
    if lead.contact_telegram:
        return f"tg:{lead.contact_telegram.lower().lstrip('@')}"
    if lead.company:
        return f"company:{slug(lead.company)}"
    return f"post:{slug(lead.title)}:{slug(lead.location or '')}"


def annual_salary(lead: Lead) -> Optional[float]:
    values = [v for v in (lead.salary_min, lead.salary_max) if v]
    if not values:
        return None
    multiplier = PERIODS_PER_YEAR.get(lead.salary_period, 1)
    return round(sum(values) / len(values) * multiplier)


# ---------- aggregation ----------

class Group:
    """All posts of one company found in this batch."""

    def __init__(self, lead: Lead):
        self.lead = lead.model_copy()
        self.titles = [lead.title]
        self.urls = [lead.source_url] if lead.source_url else []
        self.sources = [lead.source]


def aggregate(leads: List[Lead]) -> List[Group]:
    """Merges posts of the same company inside one batch.

    The same company often posts in several channels (or has several vacancies);
    for sales we need ONE row per company that remembers every post and channel.
    """
    groups: Dict[str, Group] = {}
    for lead in leads:
        key = dedupe_key(lead)
        if key not in groups:
            groups[key] = Group(lead)
            continue
        g = groups[key]
        merged = g.lead
        g.titles.append(lead.title)
        if lead.source_url and lead.source_url not in g.urls:
            g.urls.append(lead.source_url)
        if lead.source not in g.sources:
            g.sources.append(lead.source)
        merged.open_positions += lead.open_positions
        merged.times_seen = max(merged.times_seen, lead.times_seen)
        if (annual_salary(lead) or 0) > (annual_salary(merged) or 0):
            merged.salary_min, merged.salary_max = lead.salary_min, lead.salary_max
            merged.salary_period = lead.salary_period
        for field in ("contact_phone", "contact_telegram", "contact_email", "website", "company"):
            if not getattr(merged, field) and getattr(lead, field):
                setattr(merged, field, getattr(lead, field))
    return list(groups.values())


def detect_language(text: str) -> str:
    """'en' if the post is written in English (almost no Cyrillic letters), else 'ru'.

    Simple letter count instead of AI: deterministic, free and easy to test.
    """
    cyrillic = len(re.findall(r"[а-яёіїєґ]", text.lower()))
    latin = len(re.findall(r"[a-z]", text.lower()))
    if latin + cyrillic == 0:
        return "ru"
    return "en" if cyrillic / (latin + cyrillic) < 0.1 else "ru"


# ---------- the six score parts ----------

def has_keyword(text: str, keyword: str) -> bool:
    """Keyword must start at a word boundary: 'трак' matches 'траки', not 'контракт'.

    The end is left open on purpose, so Russian stems work: 'строител' -> 'строителя'.
    """
    return re.search(rf"(?<!\w){re.escape(keyword.lower())}", text) is not None


def score_role(lead: Lead, titles: List[str], profile: Dict[str, Any]) -> Tuple[int, Optional[str], str]:
    title_text = " ".join(titles).lower()
    body_text = f"{lead.description} {lead.raw_text or ''}".lower()
    best = (0.0, None)
    for role in profile["roles"]:
        for kw in role["keywords"]:
            if has_keyword(title_text, kw):
                factor = 1.0
            elif has_keyword(body_text, kw):
                factor = 0.5  # mentioned only in the text: less certain
            else:
                continue
            value = role["weight"] * factor
            if value > best[0]:
                best = (value, role["name"])
    if best[1] is None:
        # Not one of our main roles. For a pay-per-hire recruiter almost any vacancy
        # can still be worth a call, so it gets a low weight instead of the archive.
        other = profile.get("other_roles_weight", 0)
        if other > 0 and titles:
            return round(35 * other), f"Other: {titles[0]}", "Role outside the main list (low priority)"
        return 0, None, "Role is not in our talent pool"
    return round(35 * best[0]), best[1], f"Role match: {best[1]}"


def score_volume(lead: Lead) -> Tuple[int, str]:
    n = lead.open_positions
    points = 20 if n >= 5 else 15 if n >= 3 else 10 if n == 2 else 5
    return points, f"{n} open position(s)"


def score_salary(salary: Optional[float], profile: Dict[str, Any]) -> Tuple[int, str]:
    if salary is None:
        return profile["unknown_salary_points"], "Salary not specified"
    for rule in sorted(profile["salary_points"], key=lambda r: r["min_annual"], reverse=True):
        if salary >= rule["min_annual"]:
            return rule["points"], f"~${salary:,.0f}/year"
    return 0, f"~${salary:,.0f}/year"


def score_urgency(lead: Lead, titles: List[str], profile: Dict[str, Any]) -> Tuple[int, str]:
    text = f"{' '.join(titles)} {lead.description} {lead.raw_text or ''}".lower()
    found = [kw for kw in profile["urgency_keywords"] if has_keyword(text, kw)]
    if found:
        return 10, f"Urgent: '{found[0]}'"
    return 0, "No urgency signals"


def score_pain(lead: Lead) -> Tuple[int, str]:
    n = lead.times_seen
    if n >= 3:
        return 10, f"Re-posted {n} times: free hiring is not working"
    if n == 2:
        return 5, "Posted for the 2nd time"
    return 0, "First time we see this company"


def score_contact(lead: Lead) -> Tuple[int, str]:
    if lead.contact_phone or lead.contact_telegram or lead.contact_email:
        return 10, "Direct contact available"
    if lead.website:
        return 5, "Only a website, contact must be found"
    return 0, "No contact yet"


# ---------- main entry ----------

def excluded_company(lead: Lead, profile: Dict[str, Any]) -> Optional[str]:
    """Big enterprises / staffing agencies are not clients for this profile."""
    name = (lead.company or "").lower()
    for kw in profile.get("exclude_company_keywords", []):
        if re.search(rf"\b{re.escape(kw.lower())}\b", name):
            return kw
    return None


def has_direct_contact(lead: Lead) -> bool:
    return bool(lead.contact_phone or lead.contact_telegram or lead.contact_email)


def route(score: int, role_matched: bool, profile: Dict[str, Any], excluded: bool = False,
          contact: bool = True) -> str:
    """senior | junior | archive | no_contact (no_contact = do not save at all)."""
    if profile.get("require_direct_contact") and not contact:
        return "no_contact"
    rules = profile["routing"]
    if excluded or not role_matched or score < rules["junior_min"]:
        return "archive"
    return "senior" if score >= rules["senior_min"] else "junior"


def score_lead(lead: Lead, titles: List[str], profile: Dict[str, Any],
               urls: Optional[List[str]] = None, sources: Optional[List[str]] = None) -> ScoredLead:
    salary = annual_salary(lead)
    role_pts, role_name, role_reason = score_role(lead, titles, profile)
    parts = {
        "role": (role_pts, role_reason),
        "volume": score_volume(lead),
        "salary": score_salary(salary, profile),
        "urgency": score_urgency(lead, titles, profile),
        "pain": score_pain(lead),
        "contact": score_contact(lead),
    }
    total = min(100, sum(p for p, _ in parts.values()))
    excluded = excluded_company(lead, profile)
    reasons = [r for _, r in parts.values()]
    if excluded:
        reasons.insert(0, f"Excluded: company matches '{excluded}' (enterprise or staffing agency)")
    return ScoredLead(
        **lead.model_dump(),
        dedupe_key=dedupe_key(lead),
        titles=titles,
        source_urls=urls or ([lead.source_url] if lead.source_url else []),
        sources=sources or [lead.source],
        matched_role=role_name,
        annual_salary=salary,
        score=total,
        language=detect_language(f"{lead.title} {lead.description} {lead.raw_text or ''}"),
        tier=route(total, role_name is not None, profile, excluded is not None, has_direct_contact(lead)),
        breakdown={k: p for k, (p, _) in parts.items()},
        reasons=reasons,
    )


def score_batch(
    leads: List[Lead],
    profile: Dict[str, Any],
    history: Optional[Dict[str, int]] = None,
) -> List[ScoredLead]:
    """history: {dedupe_key: how many posts of this company we already have}, from the CRM.

    times_seen = posts already known + new posts in this batch, so a company that
    posts the same vacancy in 3 channels counts as 3 posts ("pain" signal).
    The API stays stateless: n8n reads the history from Airtable and passes it in.
    """
    history = history or {}
    scored = []
    for g in aggregate(leads):
        new_posts = max(1, len(g.urls))
        g.lead.times_seen = max(g.lead.times_seen, history.get(dedupe_key(g.lead), 0) + new_posts)
        scored.append(score_lead(g.lead, g.titles, profile, g.urls, g.sources))
    return sorted(scored, key=lambda s: s.score, reverse=True)
