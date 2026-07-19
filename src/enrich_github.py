"""
MATURITY signal from public GitHub org activity -- PARTIAL COVERAGE BY DESIGN.

This is a bonus signal, never a gate. Most B2B companies do not have a
discoverable public GitHub org, and that is fine: those accounts keep a
maturity_score of None and coverage.github_found=False. The score they DO get
(timing + fit) stands on its own. When an org exists, recent activity is a
reasonable proxy for technical maturity, which for Plait correlates with a
company that can self-serve an analytics tool.

Coverage skews toward dev-tool and technical companies. That skew is stated
openly here and in the README rather than hidden inside an average.

Auth: unauthenticated GitHub API allows ~60 requests/hour. Set a token in the
GITHUB_TOKEN environment variable to raise that to ~5000/hour.
"""

from __future__ import annotations

import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone  # noqa: F401

import requests

import config
from schema import Account, slugify


_API = "https://api.github.com"


def _headers() -> dict:
    h = {"User-Agent": config.USER_AGENT, "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


class RateLimited(Exception):
    """GitHub refused because the quota is gone, not because nothing was found.

    This distinction is the whole point of the class. Silently returning "no
    org found" when we were actually blocked records a coverage flag that is
    false, and this pipeline's credibility rests on those flags being true.
    """


def _raise_if_rate_limited(resp: requests.Response) -> None:
    if resp.status_code in (403, 429) and resp.headers.get("X-RateLimit-Remaining") == "0":
        reset = resp.headers.get("X-RateLimit-Reset", "")
        when = ""
        if reset.isdigit():
            mins = max(0, int((int(reset) - datetime.now(timezone.utc).timestamp()) // 60))
            when = f" Resets in ~{mins} min."
        raise RateLimited(when)


def remaining_budget() -> int | None:
    """Ask GitHub how many requests we have left. This call is itself free."""
    try:
        resp = requests.get(f"{_API}/rate_limit", headers=_headers(),
                            timeout=config.REQUEST_TIMEOUT)
        if resp.status_code == 200:
            return resp.json()["resources"]["core"]["remaining"]
    except (requests.RequestException, KeyError, ValueError):
        pass
    return None


def _probe(login: str) -> bool:
    try:
        resp = requests.get(f"{_API}/orgs/{login}", headers=_headers(),
                            timeout=config.REQUEST_TIMEOUT)
    except requests.RequestException:
        return False
    _raise_if_rate_limited(resp)
    return resp.status_code == 200 and resp.json().get("type") == "Organization"


def find_org(company_name: str, domain: str | None = None) -> str | None:
    """Best-effort: probe likely org logins and verify each is really an org.

    We avoid the search API (stricter rate limits) and probe the obvious
    candidates instead. The first live run found 0 of 7 orgs because it only
    tried the hyphenated company slug, so "TELUS Digital" became
    "telus-digital" and missed. Trying the domain label and the unhyphenated
    slug costs little and catches the common cases. A miss returns None and is
    flagged, not guessed at.
    """
    candidates: list[str] = []
    if domain:
        # monda.com -> "monda"
        candidates.append(domain.split(".")[0])
    slug = slugify(company_name)
    candidates.append(slug)
    candidates.append(slug.replace("-", ""))

    seen: set[str] = set()
    for login in candidates:
        if not login or login in seen:
            continue
        seen.add(login)
        if _probe(login):
            return login
        # No sleep between probes: with a token the budget is 5000/hour and
        # these are a handful of requests. The rate-limit guard in _probe is
        # what protects us, not a fixed delay.
        if not os.environ.get("GITHUB_TOKEN"):
            time.sleep(0.2)
    return None


def org_activity(login: str) -> dict | None:
    try:
        resp = requests.get(
            f"{_API}/orgs/{login}/repos",
            headers=_headers(),
            params={"sort": "pushed", "per_page": config.GITHUB_MAX_REPOS},
            timeout=config.REQUEST_TIMEOUT,
        )
    except requests.RequestException:
        return None
    _raise_if_rate_limited(resp)
    if resp.status_code != 200:
        return None

    repos = resp.json()
    if not isinstance(repos, list):
        return None

    cutoff = datetime.now(timezone.utc) - timedelta(days=config.GITHUB_LOOKBACK_DAYS)
    active = 0
    stars = 0
    langs: set[str] = set()
    for r in repos:
        stars += r.get("stargazers_count", 0)
        if r.get("language"):
            langs.add(r["language"])
        pushed = r.get("pushed_at")
        if pushed:
            try:
                if datetime.fromisoformat(pushed.replace("Z", "+00:00")) >= cutoff:
                    active += 1
            except ValueError:
                pass

    return {
        "org": login,
        "public_repos_seen": len(repos),
        "active_repos_90d": active,
        "total_stars": stars,
        "languages": sorted(langs),
    }


def _score(activity: dict) -> float | None:
    """Map raw activity to 0-100. Recent pushes dominate; stars are a tiebreak.

    Returns None for a dormant org, which means "no signal", not "zero
    maturity". Surge AI has a public org with nothing pushed in 90 days and was
    scoring 0.0, which ranked it *below* companies with no GitHub at all. A
    neglected public org says nothing about a company's real technical depth --
    plenty of sophisticated teams never push publicly -- so it should abstain
    rather than vote against the account.
    """
    active = activity["active_repos_90d"]
    stars = activity["total_stars"]

    if active == 0 and stars < config.GITHUB_DORMANT_STAR_FLOOR:
        return None

    # 5+ recently-pushed repos saturates the activity component.
    activity_component = min(active / 5.0, 1.0) * 80
    # 500+ stars saturates the reputation component.
    star_component = min(stars / 500.0, 1.0) * 20
    return round(activity_component + star_component, 1)


_stop = threading.Event()


def _enrich_one(acct: Account) -> str:
    """Probe one account's GitHub org. Touches only its own Account.

    Checks the shared stop flag first: once any worker hits the rate limit, the
    rest must not record "no org found", because that would turn a quota
    failure into a false coverage claim -- the exact bug this module already
    had once.
    """
    if _stop.is_set():
        return "unchecked"

    try:
        login = find_org(acct.company_name, acct.domain)
        activity = org_activity(login) if login else None
    except RateLimited:
        _stop.set()
        return "unchecked"

    acct.coverage["github_checked"] = True
    if not activity:
        acct.coverage["github_found"] = False
        acct.maturity_score = None
        return "no_org"

    acct.coverage["github_found"] = True
    acct.github = activity
    acct.maturity_score = _score(activity)
    # Found, but dormant: recorded so "no signal" stays distinguishable
    # from "no org".
    acct.coverage["github_dormant"] = acct.maturity_score is None
    return "found"


def enrich(accounts: list[Account], limit: int | None = None) -> list[Account]:
    todo = accounts[:limit] if limit is not None else accounts
    if not todo:
        return accounts

    _stop.clear()
    budget = remaining_budget()
    if budget is not None:
        need = len(todo) * 4  # up to 3 org probes + 1 repo listing per account
        print(f"[github] {budget} API requests remaining this hour")
        if budget < need and not os.environ.get("GITHUB_TOKEN"):
            print(f"[github] WARNING: roughly {need} needed. Unauthenticated GitHub "
                  f"allows 60/hour. Set GITHUB_TOKEN to raise this to 5000/hour, "
                  f"or expect accounts to go unchecked below.")

    started = time.monotonic()
    workers = min(config.HTTP_MAX_WORKERS, len(todo))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(_enrich_one, todo))

    tally = Counter(outcomes)
    found = tally["found"]
    checked = tally["found"] + tally["no_org"]
    elapsed = time.monotonic() - started

    if _stop.is_set():
        unchecked = sum(1 for a in todo if not a.coverage.get("github_checked"))
        print(f"[github] rate limit reached. Found orgs for {found}/{checked} checked "
              f"in {elapsed:.0f}s. {unchecked} accounts UNCHECKED (rate limited, "
              f"not absent). Set GITHUB_TOKEN and re-run to check them.")
    else:
        print(f"[github] found orgs for {found}/{checked} accounts in {elapsed:.0f}s "
              f"({workers} workers, partial coverage by design)")
    return accounts
