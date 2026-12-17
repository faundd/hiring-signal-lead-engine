"""Data shapes the API accepts and returns.

Kept compatible with Python 3.9 (Optional/List instead of `X | None`).
"""
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class Lead(BaseModel):
    """One job post, normalized by n8n from any source (Adzuna, Telegram, ...)."""

    source: str = Field(..., description="Where the lead came from, e.g. 'adzuna' or 'telegram:@usa_jobs'")
    source_url: Optional[str] = None
    raw_text: Optional[str] = Field(None, description="Original post text, kept for the CRM")
    company: Optional[str] = None
    title: str
    description: str = ""
    location: Optional[str] = None
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    salary_period: str = Field("year", description="hour | day | week | month | year | mile")
    posted_at: Optional[str] = None
    contact_phone: Optional[str] = None
    contact_telegram: Optional[str] = None
    contact_email: Optional[str] = None
    website: Optional[str] = None
    open_positions: int = Field(1, ge=1)
    times_seen: int = Field(1, ge=1, description="How many times this company already posted (from the CRM)")


class ScoredLead(Lead):
    dedupe_key: str
    titles: List[str] = []
    source_urls: List[str] = Field([], description="Links to every post of this company in this batch")
    sources: List[str] = Field([], description="Every channel/source where the company posted in this batch")
    matched_role: Optional[str] = None
    annual_salary: Optional[float] = None
    score: int
    tier: str = Field(..., description="senior | junior | archive | no_contact")
    language: str = Field("ru", description="ru | en: language of the post, so English-speaking reps get EN leads")
    breakdown: Dict[str, int]
    reasons: List[str]


class ScoreRequest(BaseModel):
    profile: str = "recruiting"
    leads: List[Lead]
    history: Dict[str, int] = Field(
        default_factory=dict,
        description="dedupe_key -> times already seen, read from the CRM by n8n",
    )


class ScoreResponse(BaseModel):
    profile: str
    received: int
    unique_companies: int
    leads: List[ScoredLead]
