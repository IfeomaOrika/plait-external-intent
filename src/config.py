"""
Configuration for the Plait external-intent pipeline.

Everything that encodes a *judgment* lives here so the reasoning is visible in
one place instead of being buried in the collectors. If you disagree with a
role weight or a decay half-life, this is the file to argue with.

Plait is a fictional self-serve analytics product (Free / Team / Business
tiers). Its ICP is a B2B company that is actively investing in analytics,
data, or revenue operations. The role weights below encode "how strongly does
hiring for this role imply that investment."
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# ICP role weights
# ---------------------------------------------------------------------------
# Each entry is (substring matched case-insensitively against the job title,
# weight in [0, 1]). Order matters: the first match wins, so put the more
# specific / higher-intent titles first.
#
# Weighting logic:
#   1.0  -> a person who buys or owns analytics/RevOps budget
#   0.9  -> a person who builds the analytics stack
#   0.7  -> an operations role adjacent to the buying decision
#   0.5  -> a consumer of analytics, weaker buying signal
ROLE_WEIGHTS: list[tuple[str, float]] = [
    ("head of revenue operations", 1.0),
    ("revenue operations", 1.0),
    ("revops", 1.0),
    ("head of data", 1.0),
    ("director of analytics", 1.0),
    ("director, analytics", 1.0),
    ("analytics engineer", 0.9),
    ("data engineer", 0.9),
    ("data platform", 0.9),
    ("business intelligence", 0.8),
    (" bi ", 0.8),
    ("sales operations", 0.7),
    ("marketing operations", 0.7),
    ("gtm engineer", 0.7),
    ("growth engineer", 0.6),
    ("data analyst", 0.5),
    ("analytics", 0.5),
]

# Search terms sent to the job APIs. Broad on purpose; ROLE_WEIGHTS does the
# real filtering after collection so we do not over-fit the query.
SEARCH_TERMS: list[str] = [
    "revenue operations",
    "analytics engineer",
    "data engineer",
    "business intelligence",
    "head of data",
    "sales operations",
    "marketing operations",
]

# A job whose title matches nothing in ROLE_WEIGHTS is dropped.
MIN_ROLE_WEIGHT: float = 0.5

# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
# Arbeitnow is disabled after the first live run: it is a German general job
# board and supplied 300 of 673 raw postings, none of them Plait's ICP (it
# produced holding companies and manufacturers). The lesson is that deriving
# accounts from data only helps if the data is drawn from the right population.
SOURCES = {
    "hn_whoishiring": True,   # startups / B2B SaaS, and posts carry real URLs
    "remotive": True,
    "remoteok": True,
    "arbeitnow": False,
}

# Hacker News "Ask HN: Who is hiring?" runs monthly and its population is
# overwhelmingly startups and B2B SaaS, which is the ICP a general remote board
# cannot give us. Free via the Algolia HN API, no scraping.
HN_THREADS_BACK: int = 3          # how many monthly threads to read
# search_by_date, NOT search. The /search endpoint ranks by relevance, which
# returns the most *popular* "Who is hiring?" threads of all time. That handed
# us threads from 2016 and 2020, the decay correctly scored nine-year-old posts
# at zero, and every timing score came out 0.0. Sort by date or get history.
HN_ALGOLIA_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
HN_ALGOLIA_ITEM = "https://hn.algolia.com/api/v1/items/{}"
HN_MAX_COMMENT_CHARS: int = 4000  # ignore the tail of very long posts
# Guard so the bug above cannot come back silently: a "monthly" thread older
# than this is not the current one, and the run should say so loudly.
HN_MAX_THREAD_AGE_DAYS: int = 200

# ---------------------------------------------------------------------------
# Company blocklist
# ---------------------------------------------------------------------------
# Recruiters, staffing firms, and job aggregators post ICP-shaped roles but are
# not buying an analytics product for themselves -- they are hiring on someone
# else's behalf. The first live run surfaced "JobsInMass.com" as a top account,
# which is what this exists to stop. Matched as whole words, so "Jobber" and
# "Talentful" are not caught by "jobs" or "talent".
BLOCKLIST_WORDS: list[str] = [
    "recruiting", "recruitment", "recruiters", "recruiter",
    "staffing", "headhunters", "headhunting",
    "talent acquisition", "talent solutions",
    "job board", "jobs", "careers", "employment agency",
    "outsourcing", "consultancy", "consulting group",
    "temp agency", "placement services",
]

# ---------------------------------------------------------------------------
# Timing signal (from job postings)
# ---------------------------------------------------------------------------
# Recency decay: a posting loses half its weight every HALF_LIFE_DAYS. This is
# the same "recency decay" idea used in the What Sales Sees scoring, reused so
# the two projects reason about time the same way.
HALF_LIFE_DAYS: float = 30.0

# Multiple open roles is a stronger signal than one (the company is scaling),
# but we cap the number of postings that count so a single high-volume hirer
# cannot dominate purely on posting count. This is a cost/precision cap, not a
# technical limit -- same discipline as the caps in What Sales Sees.
MAX_POSTINGS_COUNTED: int = 3

# How much each additional posting contributes, in descending order. The best
# posting carries full weight; extras add real but diminishing credit.
#
# The first calibration normalized against a flat ceiling of 3 postings, which
# assumed the typical company posts three ICP roles. On real HN data almost
# every company posts exactly one, so a fresh Data Platform req scored 22/100
# and timing sat in a 0-30 band while fit and maturity used the full 0-100.
# Timing carries the most weight in the blend, so squashing its range quietly
# made the load-bearing signal the weakest input. Now one fresh top-weight role
# lands near 70 and three saturate at 100.
POSTING_CONTRIBUTIONS: list[float] = [1.0, 0.3, 0.15]

# ---------------------------------------------------------------------------
# Fit signal (from homepage tech detection)
# ---------------------------------------------------------------------------
# Script/host signatures we look for in a company homepage. Presence of a
# product-analytics or CRM tool means the company already cares about the
# problem Plait solves (fit). Running a *competing* product-analytics tool is
# additionally a displacement opportunity, so those are scored higher.
#
# value = (label, points, is_displacement_opportunity)
TECH_SIGNATURES: dict[str, tuple[str, int, bool]] = {
    # signature substring : (label, points, displacement)
    "cdn.segment.com": ("Segment", 25, False),
    "segment.io": ("Segment", 25, False),
    "js.hs-scripts.com": ("HubSpot", 20, False),
    "hs-analytics.net": ("HubSpot", 20, False),
    "munchkin.js": ("Marketo", 15, False),
    "pardot": ("Pardot", 15, False),
    "hotjar.com": ("Hotjar", 8, False),
    # Google Analytics and Tag Manager are hygiene, not intent. Each turned up
    # on 60% of scored accounts in a live run, so they separate almost nobody
    # from anybody. At their old 8 and 6 points, twelve companies whose entire
    # stack was GA+GTM scored fit=23.3 -- a third of fit's weight for having a
    # website. They still earn a little, because running neither is itself
    # unusual, but the tools that actually indicate analytics investment have
    # to dominate.
    "google-analytics.com": ("Google Analytics", 3, False),
    "googletagmanager.com": ("Google Tag Manager", 2, False),
    # Product-analytics tools Plait would displace:
    "cdn.mxpnl.com": ("Mixpanel", 30, True),
    "mixpanel": ("Mixpanel", 30, True),
    "amplitude.com": ("Amplitude", 30, True),
    "cdn.amplitude.com": ("Amplitude", 30, True),
    "heap.io": ("Heap", 30, True),
    "heapanalytics.com": ("Heap", 30, True),
    "posthog.com": ("PostHog", 30, True),
    "pendo.io": ("Pendo", 25, True),
}

# Fit points are summed then clamped to this ceiling before normalizing to 100.
FIT_POINTS_CEILING: int = 60

# Reading the Google Tag Manager container.
#
# The first live run found exactly three analytics tools across twenty real
# SaaS companies, while 11 of 20 ran GTM and 8 ran nothing else visible. That
# is not a thin market, it is a tag manager doing its job: the real tools are
# fired by GTM at runtime and never appear in the homepage HTML. Fit was
# effectively measuring "do they use GTM".
#
# A GTM container is public. Fetching gtm.js for a container ID returns the tag
# configuration, which names the vendors it fires. No scraping, no auth.
GTM_READ_CONTAINER: bool = True
GTM_CONTAINER_URL = "https://www.googletagmanager.com/gtm.js?id={}"
GTM_ID_PATTERN = r"GTM-[A-Z0-9]{4,10}"
GTM_MAX_CONTAINERS: int = 2  # a site can embed more than one; cap the fetches

# Legal/structural suffixes stripped before guessing a domain from a name.
# The first live run tried "eflymarketplaceservicesgmbh.com" and failed, which
# is why this list exists. Domain guessing is still a fallback: the HN source
# gives us the company's real URL, and a real URL always wins over a guess.
LEGAL_SUFFIXES: list[str] = [
    "gmbh", "holding", "ag", "kg", "mbh", "bv", "nv", "sa", "srl", "spa",
    "inc", "llc", "ltd", "limited", "corp", "corporation", "co",
    "plc", "pty", "oy", "ab", "as",
    "group", "technologies", "technology", "software", "labs", "systems",
    "solutions", "services", "digital", "media", "ventures",
]

# ---------------------------------------------------------------------------
# Maturity signal (from GitHub org activity) -- PARTIAL COVERAGE
# ---------------------------------------------------------------------------
# Only companies with a discoverable public GitHub org get a maturity score.
# This is a bonus signal, never a gate. Coverage is flagged per account.
GITHUB_LOOKBACK_DAYS: int = 90
GITHUB_MAX_REPOS: int = 30  # cap repos inspected per org (rate-limit friendly)
# An org with no pushes in the lookback window and fewer stars than this is
# dormant, and scores None ("no signal") rather than 0 ("no maturity"). A
# well-starred but quiet org still counts: the reputation is real.
GITHUB_DORMANT_STAR_FLOOR: int = 50

# ---------------------------------------------------------------------------
# Blended external_intent_score weights
# ---------------------------------------------------------------------------
# Timing leads because a dated hiring signal is the credibility win this whole
# project exists to demonstrate. When maturity is missing (the common case),
# its weight is redistributed across timing and fit -- see score.py.
WEIGHTS = {
    "timing": 0.55,
    "fit": 0.30,
    "maturity": 0.15,
}

# ---------------------------------------------------------------------------
# HTTP politeness
# ---------------------------------------------------------------------------
USER_AGENT = "plait-external-intent/1.0 (portfolio project; contact via GitHub IfeomaOrika)"

# Politeness is per-host, not global. Every account is a different company on a
# different server, so sleeping between foxglove.dev and surgehq.ai protects
# nobody and just made a 25-account run take minutes. We pause between repeated
# hits on the SAME host (the job APIs, googletagmanager) and run different hosts
# concurrently.
REQUEST_PAUSE = 1.0        # between repeated calls to one host

# Enrichment fans out across many *different* hosts -- one homepage each for 25
# unrelated companies. There is no politeness reason to serialize that or to
# sleep a second between two strangers' servers; the pause exists to avoid
# hammering a single host, which is why the job-API adapters still use it when
# they page. Running them one at a time cost 3-7 minutes a run, most of it
# spent waiting or deliberately sleeping.
#
# Each host still sees only one or two requests, so this is not more load on
# anyone, just less idling on our side.
HTTP_MAX_WORKERS = 8
ENRICH_WORKERS = 8         # parallel homepage/GitHub lookups across hosts

# A dead host used to cost 30s: 15s waiting on https, then 15s more retrying
# http. Most of a slow run was spent learning nothing.
REQUEST_TIMEOUT = 8        # seconds
CONNECT_TIMEOUT = 4        # fail fast when a host doesn't exist at all
HTTP_FALLBACK = False      # https-only; a company site that is http-only in 2026
                           # is not a serious analytics buyer anyway
