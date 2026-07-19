"""
FIT signal: detect a company's analytics/CRM stack from its homepage.

Why build our own detection instead of using BuiltWith: BuiltWith's free tier
is too thin to run across a whole account set. Fetching a homepage and matching
known script signatures is free, transparent, and good enough for a fit signal.
We are not claiming a full technographic profile -- just "do they already run
tools that mean they care about the problem Plait solves."

Two flavors of fit:
  - adjacent tools (Segment, HubSpot, GA...) -> they invest in data/marketing
  - competing product-analytics tools (Mixpanel, Amplitude, Heap, PostHog...)
    -> Plait displacement opportunity, scored higher

Domain resolution is best-effort. A company name does not reliably map to a
domain without a paid enrichment API, so we guess a domain, verify it resolves,
and flag `domain_found` honestly when we cannot.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests

import config
from schema import Account


_STRIP = re.compile(r"[^a-z0-9]")
# "oscilar.com", "ipinfo.io", "yuzu.health" -- a name that is already a domain.
_LOOKS_LIKE_DOMAIN = re.compile(r"^[a-z0-9][a-z0-9.-]*\.[a-z]{2,12}$")


def guess_domain(company_name: str) -> str:
    """Fallback only: strip the name to alnum and append .com.

    Used when the source did not state a URL. It is a guess and it misses a lot
    -- the first live run turned "eFLY Marketplace Services GmbH" into
    "eflymarketplaceservicesgmbh.com", which does not exist. Stripping legal and
    structural suffixes first makes the guess less bad, but the real fix is
    preferring a URL the source stated outright. A miss is surfaced as
    coverage.domain_found=False, not silently dropped.
    """
    name = company_name.strip().lower()

    # Some companies just are their domain: "Oscilar.com", "IPinfo.io". The
    # first run mangled those into "oscilarcom.com" by stripping the dot.
    if _LOOKS_LIKE_DOMAIN.match(name):
        return name

    words = [w for w in re.split(r"[^a-z0-9]+", name) if w]
    # Drop trailing legal/structural words: "Acme Software Solutions" -> "acme".
    while len(words) > 1 and words[-1] in config.LEGAL_SUFFIXES:
        words.pop()
    core = "".join(words)
    return f"{core}.com" if core else ""


_CAMEL_SPLIT = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _name_tokens(company_name: str) -> list[str]:
    """Meaningful words in a company name, for verifying a guessed domain.

    Splits camelCase first, so "DoubleVerify" reads as two words rather than
    one. That matters for is_guessable below.
    """
    spaced = _CAMEL_SPLIT.sub(" ", company_name)
    words = [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if len(w) > 1]
    return [w for w in words if w not in config.LEGAL_SUFFIXES]


def is_guessable(company_name: str) -> bool:
    """Is this name distinctive enough that guessing a domain means anything?

    Guessing a domain from a name and then "verifying" it by checking the name
    appears on the page is circular. "Tower" guesses tower.com, and the word
    tower is obviously on tower.com, so it passes -- but that only proves the
    site is called Tower, not that it is *the* Tower that posted the job. On a
    live run this waved through Tower, Baton and Chronograph (a watch term),
    all of which scored fit=0, which is what landing on an unrelated site looks
    like.

    A name is guessable when it can't collide with much: it is already a domain
    (Oscilar.com), it has two or more words (Connie Health), or it is camelCase
    (DoubleVerify). A single plain word needs a URL stated by the source.

    The known cost: single-word invented brands like Scribd get rejected even
    though scribd.com is certainly them. Telling "Scribd" from "Tower" needs a
    dictionary, and a wrong company in the top ten is worse than a missing one.
    """
    name = company_name.strip()
    if _LOOKS_LIKE_DOMAIN.match(name.lower()):
        return True
    return len(_name_tokens(name)) >= 2


def verify_domain(company_name: str, html: str) -> bool:
    """Does this page actually belong to this company?

    A guessed domain resolves to *a* website, not necessarily the right one.
    "Baton" guesses baton.com, which may be a different Baton entirely, and we
    would then attribute a stranger's tech stack to the prospect. That is the
    Greenhouse bug in a better disguise: a confident score built on the wrong
    company.

    The check is cheap because we already hold the HTML: the company's name
    should appear on its own homepage.

    Match on the whole name, not a fragment of it. An earlier version anchored
    on the longest token, which broke both ways: "DoubleVerify" splits to
    double + verify, and neither is a whole word on a page that only ever says
    "DoubleVerify", so the correct domain got rejected. And "Assura Protect"
    anchored on "protect", which appears on half the web, so wrong domains got
    accepted. Splitting a name is right for judging distinctiveness and wrong
    for confirming identity.
    """
    hay = html.lower()
    name = company_name.strip().lower()

    candidates: set[str] = {" ".join(name.split())}
    tokens = _name_tokens(company_name)
    if tokens:
        candidates.add(" ".join(tokens))   # "connie health"
        candidates.add("".join(tokens))    # "doubleverify"
    if _LOOKS_LIKE_DOMAIN.match(name):
        # The name is the domain, so the label carries the identity.
        candidates.add(name.split(".")[0])

    # Whole word only: a plain substring test matches "Baton" against
    # "Batonics Chemicals" and verifies the wrong company's site.
    return any(
        re.search(rf"\b{re.escape(c)}\b", hay) for c in candidates if len(c) > 1
    )


_local = threading.local()


def _session() -> requests.Session:
    """One pooled session per thread. Reuses TCP connections and TLS
    handshakes, which is most of the cost of a small page fetch."""
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": config.USER_AGENT})
        _local.session = s
    return s


def fetch_homepage(domain: str) -> str | None:
    schemes = ("https://", "http://") if config.HTTP_FALLBACK else ("https://",)
    for scheme in schemes:
        try:
            resp = _session().get(
                scheme + domain,
                timeout=(config.CONNECT_TIMEOUT, config.REQUEST_TIMEOUT),
                allow_redirects=True,
            )
            if resp.status_code < 400 and resp.text:
                return resp.text
        except requests.RequestException:
            continue
    return None


def find_gtm_ids(html: str) -> list[str]:
    """Pull GTM container IDs out of a page."""
    ids = []
    for match in re.findall(config.GTM_ID_PATTERN, html, re.I):
        gid = match.upper()
        if gid not in ids:
            ids.append(gid)
    return ids[: config.GTM_MAX_CONTAINERS]


_gtm_cache: dict[str, str | None] = {}
_gtm_lock = threading.Lock()


def fetch_gtm_container(gtm_id: str) -> str | None:
    """Fetch a GTM container's public config, once per container ID.

    A container is served to any visitor by design -- the browser has to read it
    to fire the tags. So this is the same public data a page load would get,
    just without executing it.

    Cached because every container fetch hits the same host, and companies do
    share container IDs across their marketing and docs sites. The cache is the
    only reason fanning this out doesn't turn into repeat traffic at Google.
    """
    with _gtm_lock:
        if gtm_id in _gtm_cache:
            return _gtm_cache[gtm_id]

    body: str | None = None
    try:
        resp = _session().get(
            config.GTM_CONTAINER_URL.format(gtm_id),
            timeout=(config.CONNECT_TIMEOUT, config.REQUEST_TIMEOUT),
        )
        if resp.status_code < 400 and resp.text:
            body = resp.text
    except requests.RequestException:
        body = None

    with _gtm_lock:
        _gtm_cache[gtm_id] = body
    return body


def _match_signatures(blob: str, labels: list[str], seen: set[str]) -> int:
    points = 0
    lowered = blob.lower()
    for signature, (label, pts, _displacement) in config.TECH_SIGNATURES.items():
        if signature in lowered and label not in seen:
            seen.add(label)
            labels.append(label)
            points += pts
    return points


def detect_tech(html: str) -> tuple[list[str], int, bool]:
    """Return (labels_detected, raw_points, looked_inside_gtm).

    Scans the homepage, then follows any GTM container and scans that too.
    Without the second step this function mostly detects GTM itself: on the
    first live run it found PostHog once, Amplitude once and GA once across
    twenty real SaaS companies, because everything else was inside the tag
    manager.
    """
    labels: list[str] = []
    seen: set[str] = set()
    points = _match_signatures(html, labels, seen)

    looked_inside = False
    if config.GTM_READ_CONTAINER:
        for gtm_id in find_gtm_ids(html):
            container = fetch_gtm_container(gtm_id)
            if not container:
                continue
            looked_inside = True
            points += _match_signatures(container, labels, seen)

    return labels, points, looked_inside


def _enrich_one(acct: Account) -> str:
    """Enrich a single account. Touches only its own Account, so it is safe to
    run these concurrently. Returns a short outcome tag for the counters."""
    acct.coverage["enriched"] = True

    # Prefer the domain the source stated; fall back to guessing, but only
    # when the name is distinctive enough for a guess to mean anything.
    was_stated = acct.domain is not None
    if not was_stated and not is_guessable(acct.company_name):
        acct.coverage["domain_found"] = False
        acct.coverage["name_too_generic_to_guess"] = True
        acct.fit_score = None
        return "not_guessable"

    domain = acct.domain or guess_domain(acct.company_name)
    html = fetch_homepage(domain) if domain else None

    acct.coverage["techstack_checked"] = True
    if html is None:
        acct.domain = None
        acct.coverage["domain_found"] = False
        # No homepage means we never looked, so fit abstains rather than
        # scoring 0. Scoring 0 here put Tower and Conservation Metrics in
        # the top ten on a signal nobody had measured.
        acct.fit_score = None
        return "no_homepage"

    # A stated URL is trusted. A guessed one has to prove it's the right
    # company before we score anything off it.
    if not was_stated:
        if not verify_domain(acct.company_name, html):
            acct.domain = None
            acct.coverage["domain_found"] = False
            acct.coverage["domain_guess_rejected"] = True
            acct.fit_score = None
            return "rejected"
        acct.coverage["domain_guess_verified"] = True

    acct.domain = domain
    acct.coverage["domain_found"] = True
    labels, points, looked_inside_gtm = detect_tech(html)
    acct.tech_detected = labels
    acct.coverage["gtm_container_read"] = looked_inside_gtm
    clamped = min(points, config.FIT_POINTS_CEILING)
    acct.fit_score = round(clamped / config.FIT_POINTS_CEILING * 100, 1)
    # Raw points before clamping, kept so the ceiling can be calibrated
    # against real data. FIT_POINTS_CEILING was set when GTM was hiding
    # every tool; reading containers may push scores past it and flatten
    # the top of the range.
    acct.coverage["fit_points_raw"] = points
    acct.coverage["fit_clamped"] = points > config.FIT_POINTS_CEILING
    return "gtm_read" if looked_inside_gtm else "scored"


def enrich(accounts: list[Account], limit: int | None = None) -> list[Account]:
    """Attach fit_score + tech_detected to each account.

    Fans out across accounts because each one is a different company's server.
    See config.HTTP_MAX_WORKERS for why that is polite as well as faster.
    """
    todo = accounts[:limit] if limit is not None else accounts
    if not todo:
        return accounts

    started = time.monotonic()
    workers = min(config.HTTP_MAX_WORKERS, len(todo))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(_enrich_one, todo))

    tally = Counter(outcomes)
    elapsed = time.monotonic() - started
    print(f"[techstack] checked {len(todo)} accounts in {elapsed:.0f}s "
          f"({workers} workers), read {tally['gtm_read']} GTM containers | "
          f"skipped {tally['not_guessable']} names too generic to guess, "
          f"rejected {tally['rejected']} guesses that didn't name the company")
    return accounts
