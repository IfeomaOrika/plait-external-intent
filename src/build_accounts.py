"""
Turn raw job postings into accounts with a TIMING score.

Timing is the load-bearing signal of this project: a dated hiring post is a
public, verifiable statement that a company is spending on the problem Plait
solves. The score rewards recency and intent strength, and caps posting volume
so one high-volume hirer can't win on quantity alone.

    per-posting value = role_weight * 0.5 ** (age_days / HALF_LIFE_DAYS)
    company timing    = sum of the top-N per-posting values, normalized to 100
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from urllib.parse import urlparse

import config
from schema import Account, JobPosting, slugify

_BLOCK_RE = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in config.BLOCKLIST_WORDS) + r")\b",
    re.I,
)


_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _normalize_for_block(company_name: str) -> str:
    """Split run-together names so whole-word matching can see the words.

    "JobsInMass.com" is one word to a regex, so \\bjobs\\b never matches it.
    Splitting on camelCase and punctuation turns it into "Jobs In Mass com",
    which does match, while leaving "Jobber" as a single word that does not.
    """
    spaced = _CAMEL_RE.sub(" ", company_name)
    return re.sub(r"[^A-Za-z0-9]+", " ", spaced)


def is_blocked(company_name: str) -> bool:
    """Recruiters and job boards hire on someone else's behalf.

    They post ICP-shaped roles but are not buying an analytics product, so a
    high score for them is a false positive. The first live run put
    "JobsInMass.com" in the top ten, which is what this filters out.
    """
    return bool(_BLOCK_RE.search(_normalize_for_block(company_name)))


def _domain_from_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host or None


def _role_weight(title: str) -> float:
    t = f" {title.lower()} "
    for needle, weight in config.ROLE_WEIGHTS:
        if needle in t:
            return weight
    return 0.0


def _age_days(published: datetime | None, now: datetime) -> float:
    if published is None:
        # No date -> treat as one half-life old. We don't throw it away (the
        # company signal is still real) but we don't reward it with recency.
        return config.HALF_LIFE_DAYS
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return max(0.0, (now - published).total_seconds() / 86400.0)


def _decayed_value(weight: float, age_days: float) -> float:
    return weight * (0.5 ** (age_days / config.HALF_LIFE_DAYS))


def build(postings: list[JobPosting], now: datetime | None = None) -> list[Account]:
    now = now or datetime.now(timezone.utc)

    # 1. keep only ICP-relevant postings from companies we'd actually sell to
    relevant: list[JobPosting] = []
    blocked = 0
    for p in postings:
        if is_blocked(p.company_name):
            blocked += 1
            continue
        w = _role_weight(p.title)
        if w >= config.MIN_ROLE_WEIGHT:
            p.role_weight = w
            relevant.append(p)
    if blocked:
        print(f"[accounts] dropped {blocked} postings from recruiters/job boards")

    # 2. group by company
    by_company: dict[str, list[JobPosting]] = defaultdict(list)
    for p in relevant:
        by_company[p.company_name].append(p)

    # 3. score each company's timing
    accounts: list[Account] = []
    for company, jobs in by_company.items():
        values = sorted(
            (_decayed_value(j.role_weight, _age_days(j.published_at, now)) for j in jobs),
            reverse=True,
        )
        counted = values[: config.MAX_POSTINGS_COUNTED]

        # The best posting carries full weight; extras add diminishing credit.
        # A single fresh weight-1.0 role lands near 100 rather than near 33.
        raw = sum(v * c for v, c in zip(counted, config.POSTING_CONTRIBUTIONS))
        timing = round(min(raw, 1.0) * 100, 1)

        # A URL stated by the source always beats guessing one from the name.
        stated = Counter(
            d for d in (_domain_from_url(j.company_url) for j in jobs) if d
        )
        domain = stated.most_common(1)[0][0] if stated else None

        acct = Account(
            account_id=slugify(company),
            company_name=company,
            domain=domain,
            timing_score=timing,
            open_roles=[
                {
                    "title": j.title,
                    "url": j.url,
                    "published_at": j.published_at.isoformat() if j.published_at else None,
                    "role_weight": j.role_weight,
                    "source": j.source,
                }
                for j in sorted(jobs, key=lambda x: x.role_weight, reverse=True)
            ],
            collected_at=now.isoformat(),
        )
        acct.coverage["domain_stated_by_source"] = domain is not None
        accounts.append(acct)

    accounts.sort(key=lambda a: a.timing_score, reverse=True)
    print(f"[accounts] {len(accounts)} companies from {len(relevant)} ICP-relevant postings")
    return accounts
