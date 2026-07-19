"""
Data shapes for the pipeline.

The important design decision lives in `Account`: its columns are chosen to be
*merge-ready* with the What Sales Sees account table. `account_id`,
`company_name`, and `domain` are the join keys; `external_intent_score` is the
one new column a downstream warehouse (Project 6) would consume. Nothing here
depends on What Sales Sees, but it is shaped to slot into it without a rewrite.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional


@dataclass
class JobPosting:
    """One normalized job posting from any source adapter."""

    source: str                 # "hn_whoishiring" | "remotive" | "remoteok" | "arbeitnow"
    source_id: str
    company_name: str
    title: str
    url: str
    published_at: Optional[datetime]  # None if the source omitted a date
    role_weight: float = 0.0          # filled in by build_accounts
    # The company's own URL when the source states it outright. HN posts almost
    # always include one. A stated URL beats guessing a domain from the name.
    company_url: Optional[str] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["published_at"] = self.published_at.isoformat() if self.published_at else None
        return d

    def dedupe_key(self) -> tuple[str, str]:
        """Identity for de-duplication: same company + same role is one signal.

        The first live run had TELUS Digital topping the board on three copies
        of one "Online Data Analyst Canada" req posted per region. Three copies
        of a job is not three times the intent.
        """
        title = " ".join(self.title.lower().split())
        for noise in ("(m/w/d)", "(d/f/m)", "(f/m/d)", "(m/f/d)", "(remote)"):
            title = title.replace(noise, "")
        return (self.company_name.strip().lower(), " ".join(title.split()))


@dataclass
class Account:
    """A real company, keyed to be joinable with the WSS account table."""

    account_id: str             # slug derived from company name; stable join key
    company_name: str
    domain: Optional[str] = None

    # --- signal components (each normalized 0-100) ---
    timing_score: float = 0.0
    # None when we never resolved a domain, i.e. nobody fetched a homepage.
    # 0.0 means we did fetch one and found no tools. Those are different claims
    # and collapsing them into 0.0 puts "we didn't look" on the leaderboard.
    fit_score: Optional[float] = None
    # None when no GitHub org was found, or the org exists but is dormant.
    maturity_score: Optional[float] = None

    # --- blended output ---
    # None until the account has been enriched. An account that was collected
    # but never enriched has fit=0 because nobody looked, not because it runs
    # no tools. Scoring it anyway and ranking it against enriched accounts
    # compares two different things, so it stays None instead.
    external_intent_score: Optional[float] = None

    # --- evidence, so a human can audit any score ---
    open_roles: list[dict] = field(default_factory=list)   # [{title,url,published_at,role_weight}]
    tech_detected: list[str] = field(default_factory=list)  # ["Segment","Mixpanel",...]
    github: Optional[dict] = None                           # {org, active_repos, stars, ...}

    # --- coverage flags: honesty, made queryable ---
    coverage: dict = field(default_factory=lambda: {
        "enriched": False,
        "domain_found": False,
        "techstack_checked": False,
        # github_checked False means we never got to look (rate limit).
        # github_checked True + github_found False means we looked and there is
        # no public org. Collapsing those two into one flag would record a
        # coverage claim that isn't true.
        "github_checked": False,
        "github_found": False,
    })

    collected_at: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def slugify(name: str) -> str:
    """Stable, lowercase account_id from a company name."""
    keep = [c.lower() if c.isalnum() else "-" for c in name.strip()]
    slug = "".join(keep)
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-") or "unknown"
