"""
Collect real, dated job postings from free public sources.

Source selection is the most important decision in this file. The first live run
pulled 673 postings from three general job boards and produced 7 accounts, of
which the top names were a hospital, a metals holding company, and a job board.
Deriving accounts from data only works if the data is drawn from the right
population. So the primary source is now Hacker News "Ask HN: Who is hiring?",
whose population is overwhelmingly startups and B2B SaaS, and whose posts state
the company's real URL.

  - HN Who is Hiring  via the free Algolia HN API   (primary; ICP-matched)
  - Remotive          https://remotive.com/api/remote-jobs
  - RemoteOK          https://remoteok.com/api
  - Arbeitnow         disabled, see config.SOURCES

Each adapter normalizes into the shared JobPosting schema so the rest of the
pipeline never has to know which board a posting came from.
"""

from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime, timezone
from typing import Iterable
from urllib.parse import urlparse

import requests

import config
from schema import JobPosting


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------
def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _parse_epoch(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (ValueError, TypeError, OSError):
        return None


def _get(url: str, params: dict | None = None) -> object:
    resp = requests.get(
        url,
        params=params,
        headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"},
        timeout=config.REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# Hacker News "Who is hiring?" (primary source)
# ---------------------------------------------------------------------------
_TAG_RE = re.compile(r"<[^>]+>")
_HREF_RE = re.compile(r'href="([^"]+)"')
_PARENS_RE = re.compile(r"\([^)]*\)")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')]+")

# Openers that mean the line is someone talking, not a company name. The first
# HN run pulled "Hi all, I built a new searcher" in as an account.
_PROSE_OPENERS = (
    "hi ", "hi,", "hey ", "hey,", "hello ", "hello,", "i built", "i am ",
    "i'm ", "im ", "we are ", "we're ", "looking for", "this is ", "my name",
    "greetings", "ask hn", "edit:", "note:",
)
# A company name is a name. Anything longer is a sentence.
_MAX_NAME_WORDS = 5

# HN's own domains, ATS platforms, job boards, and socials are never the hiring
# company. Getting this list wrong is expensive and silent: the first run let
# Greenhouse's short link grnh.se through, so Baton and Chronograph were both
# "resolved" to the same Greenhouse page and we scored an ATS vendor's tech
# stack instead of theirs.
_NOT_COMPANY_HOSTS = {
    # HN and socials
    "news.ycombinator.com", "ycombinator.com", "github.com", "gitlab.com",
    "linkedin.com", "twitter.com", "x.com", "youtube.com", "medium.com",
    "facebook.com", "instagram.com", "bsky.app", "mastodon.social",
    # docs / generic hosts
    "notion.so", "docs.google.com", "google.com", "drive.google.com",
    "forms.gle", "airtable.com", "typeform.com", "calendly.com",
    # applicant tracking systems
    "greenhouse.io", "grnh.se", "lever.co", "ashbyhq.com", "workable.com",
    "paylocity.com", "myworkdayjobs.com", "workday.com", "bamboohr.com",
    "jobvite.com", "smartrecruiters.com", "recruitee.com", "teamtailor.com",
    "personio.de", "personio.com", "breezy.hr", "applytojob.com",
    "rippling.com", "gusto.com", "hire.withgoogle.com", "icims.com",
    "taleo.net", "successfactors.com", "jazzhr.com", "polymer.co",
    "trinethire.com", "pinpointhq.com", "join.com", "dover.com",
    # job boards / aggregators
    "devitjobs.uk", "indeed.com", "glassdoor.com", "monster.com",
    "ziprecruiter.com", "dice.com", "otta.com", "wellfound.com", "angel.co",
    "remoteok.com", "remotive.com", "weworkremotely.com", "arbeitnow.com",
    "builtin.com", "hnhiring.com", "workatastartup.com",
}


def _strip_html(raw: str) -> str:
    text = raw.replace("<p>", "\n").replace("</p>", "\n")
    text = _TAG_RE.sub(" ", text)
    return html.unescape(text)


def _hn_company_name(first_line: str) -> str:
    """HN hiring posts nearly always lead with the company name.

    Common shapes:
        Acme | Senior Engineer | Remote | $150k
        Acme (YC W21) - Analytics Engineer - NYC
        Acme Inc. -- Data Engineer -- Berlin

    Take the first delimited chunk and clean it up. This is the messy part of
    the HN tradeoff: the population is right, but the company name lives in
    freeform text rather than a field.
    """
    # Drop parentheticals whole: "(YC W21)", "(yuzu.health, Series A)", and
    # "(https://surgehq.ai)". Stripping the URL but leaving the brackets is how
    # the first run produced "Surge AI ( )".
    line = _PARENS_RE.sub(" ", first_line)
    line = _URL_IN_TEXT_RE.sub(" ", line)
    for delim in ("|", " - ", " -- ", " – ", " — ", ":"):
        if delim in line:
            line = line.split(delim)[0]
            break
    line = " ".join(line.split())
    line = line.strip(" .,-*_\t–—")

    if len(line) > 60 or len(line) < 2:
        return ""
    lowered = line.lower()
    if lowered.startswith(_PROSE_OPENERS):
        return ""
    if len(line.split()) > _MAX_NAME_WORDS:
        return ""
    return line


# Subdomains that front the same company. We want the marketing site, since
# that is where the analytics stack lives -- a docs subdomain often has none.
_STRIP_SUBDOMAINS = (
    "docs.", "doc.", "blog.", "jobs.", "careers.", "help.", "support.",
    "app.", "my.", "portal.", "status.", "developers.", "developer.", "api.",
)


def _apex(host: str) -> str:
    """docs.ditto.live -> ditto.live. Only strips known front subdomains."""
    for prefix in _STRIP_SUBDOMAINS:
        if host.startswith(prefix) and host.count(".") >= 2:
            return host[len(prefix):]
    return host


def _hn_company_url(raw_html: str, text: str) -> str | None:
    """Pull the company's own URL out of the post, ignoring ATS/social links.

    This is why HN is worth the parsing mess: a stated URL beats guessing a
    domain from a company name, which is what failed on the first live run.
    """
    candidates = _HREF_RE.findall(raw_html) + _URL_IN_TEXT_RE.findall(text)
    for url in candidates:
        try:
            host = urlparse(url).netloc.lower()
        except ValueError:
            continue
        if host.startswith("www."):
            host = host[4:]
        if not host:
            continue
        if any(host == h or host.endswith("." + h) for h in _NOT_COMPANY_HOSTS):
            continue
        return f"https://{_apex(host)}"
    return None


def _hn_thread_ids() -> list[str]:
    """Find the most recent monthly 'Who is hiring?' story IDs.

    Uses search_by_date. The plain /search endpoint ranks by relevance and will
    happily return the 2016 thread, which is how the first HN run scored every
    account's timing at 0.0.
    """
    try:
        data = _get(config.HN_ALGOLIA_SEARCH, {
            "tags": "story,author_whoishiring",
            "query": "who is hiring",
            "hitsPerPage": 30,
        })
    except Exception as exc:  # noqa: BLE001
        print(f"[hn] thread search failed: {exc}")
        return []

    hits = []
    for hit in data.get("hits", []):
        title = (hit.get("title") or "").lower()
        # The same account also posts "Who wants to be hired?" and "Freelancer?".
        if "who is hiring" not in title or "wants to be hired" in title:
            continue
        created = _parse_iso(hit.get("created_at"))
        if not created:
            continue
        hits.append((created, str(hit["objectID"])))

    # Newest first, regardless of what order the API handed them back.
    hits.sort(reverse=True)
    chosen = hits[: config.HN_THREADS_BACK]

    if not chosen:
        print("[hn] WARNING: no 'Who is hiring?' threads found")
        return []

    now = datetime.now(timezone.utc)
    newest_age = (now - chosen[0][0]).days
    if newest_age > config.HN_MAX_THREAD_AGE_DAYS:
        print(f"[hn] WARNING: newest thread is {newest_age} days old. "
              f"Expected a monthly thread. Timing scores will be near zero.")

    for created, tid in chosen:
        print(f"[hn] thread {tid} from {created.date()} ({(now - created).days}d old)")
    return [tid for _, tid in chosen]


def from_hn_whoishiring() -> list[JobPosting]:
    out: list[JobPosting] = []
    role_needles = [n for n, _ in config.ROLE_WEIGHTS]

    for thread_id in _hn_thread_ids():
        try:
            item = _get(config.HN_ALGOLIA_ITEM.format(thread_id))
        except Exception as exc:  # noqa: BLE001
            print(f"[hn] thread {thread_id} failed: {exc}")
            continue

        for comment in item.get("children") or []:
            raw = comment.get("text") or ""
            if not raw:
                continue
            raw = raw[: config.HN_MAX_COMMENT_CHARS]
            text = _strip_html(raw)
            lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
            if not lines:
                continue

            company = _hn_company_name(lines[0])
            if not company:
                continue

            # One HN post is one company that may list several roles. Emit a
            # posting per distinct ICP role mentioned; dedupe cleans the rest.
            lowered = " " + text.lower() + " "
            matched = {n for n in role_needles if n in lowered}
            if not matched:
                continue

            published = _parse_iso(comment.get("created_at"))
            company_url = _hn_company_url(raw, text)
            for needle in matched:
                out.append(JobPosting(
                    source="hn_whoishiring",
                    source_id=f"{comment.get('id')}-{needle.strip().replace(' ', '_')}",
                    company_name=company,
                    title=needle.strip().title(),
                    url=f"https://news.ycombinator.com/item?id={comment.get('id')}",
                    published_at=published,
                    company_url=company_url,
                ))
        time.sleep(config.REQUEST_PAUSE)

    print(f"[hn] {len(out)} ICP-role postings")
    return out


# ---------------------------------------------------------------------------
# General remote boards (secondary)
# ---------------------------------------------------------------------------
def from_remotive(search_terms: list[str]) -> list[JobPosting]:
    out: list[JobPosting] = []
    for term in search_terms:
        try:
            data = _get("https://remotive.com/api/remote-jobs", {"search": term})
        except Exception as exc:  # noqa: BLE001 - one bad term shouldn't kill the run
            print(f"[remotive] '{term}' failed: {exc}")
            continue
        for j in data.get("jobs", []):
            out.append(JobPosting(
                source="remotive",
                source_id=str(j.get("id")),
                company_name=(j.get("company_name") or "").strip(),
                title=(j.get("title") or "").strip(),
                url=j.get("url", ""),
                published_at=_parse_iso(j.get("publication_date")),
            ))
        time.sleep(config.REQUEST_PAUSE)
    return out


def from_remoteok() -> list[JobPosting]:
    try:
        data = _get("https://remoteok.com/api")
    except Exception as exc:  # noqa: BLE001
        print(f"[remoteok] failed: {exc}")
        return []
    out: list[JobPosting] = []
    for j in data:
        # The first element is a legal-notice object, not a job.
        if not isinstance(j, dict) or "position" not in j:
            continue
        published = _parse_iso(j.get("date")) or _parse_epoch(j.get("epoch"))
        out.append(JobPosting(
            source="remoteok",
            source_id=str(j.get("id") or j.get("slug")),
            company_name=(j.get("company") or "").strip(),
            title=(j.get("position") or "").strip(),
            url=j.get("url", ""),
            published_at=published,
            company_url=j.get("company_url") or None,
        ))
    return out


def from_arbeitnow() -> list[JobPosting]:
    out: list[JobPosting] = []
    url = "https://www.arbeitnow.com/api/job-board-api"
    pages = 0
    while url and pages < 3:  # cap paging; be polite
        try:
            data = _get(url)
        except Exception as exc:  # noqa: BLE001
            print(f"[arbeitnow] failed: {exc}")
            break
        for j in data.get("data", []):
            out.append(JobPosting(
                source="arbeitnow",
                source_id=str(j.get("slug")),
                company_name=(j.get("company_name") or "").strip(),
                title=(j.get("title") or "").strip(),
                url=j.get("url", ""),
                published_at=_parse_epoch(j.get("created_at")),
            ))
        url = (data.get("links") or {}).get("next")
        pages += 1
        time.sleep(config.REQUEST_PAUSE)
    return out


# ---------------------------------------------------------------------------
# Dedupe
# ---------------------------------------------------------------------------
def dedupe(postings: list[JobPosting]) -> list[JobPosting]:
    """Same company + same role is one signal, not several.

    The first live run had TELUS Digital topping the board on three copies of
    one "Online Data Analyst Canada" req posted per region.
    """
    best: dict[tuple[str, str], JobPosting] = {}
    for p in postings:
        key = p.dedupe_key()
        held = best.get(key)
        if held is None:
            best[key] = p
            continue
        # Prefer a dated copy, then the newer one, then one stating a URL.
        if p.published_at and not held.published_at:
            best[key] = p
        elif p.published_at and held.published_at and p.published_at > held.published_at:
            best[key] = p
        elif p.company_url and not held.company_url:
            best[key] = p
    dropped = len(postings) - len(best)
    if dropped:
        print(f"[dedupe] dropped {dropped} duplicate postings")
    return list(best.values())


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def collect_all() -> list[JobPosting]:
    """Pull from every enabled source, dedupe, and return the combined list."""
    postings: list[JobPosting] = []
    if config.SOURCES.get("hn_whoishiring"):
        postings += from_hn_whoishiring()
    if config.SOURCES.get("remotive"):
        postings += from_remotive(config.SEARCH_TERMS)
    if config.SOURCES.get("remoteok"):
        postings += from_remoteok()
    if config.SOURCES.get("arbeitnow"):
        postings += from_arbeitnow()

    postings = [p for p in postings if p.company_name]
    print(f"[collect] {len(postings)} raw postings from enabled sources")
    postings = dedupe(postings)
    print(f"[collect] {len(postings)} after dedupe")
    return postings


def load_fixture(path: str) -> list[JobPosting]:
    """Load postings from a saved fixture (offline testing only)."""
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    out = []
    for j in raw:
        out.append(JobPosting(
            source=j["source"],
            source_id=j["source_id"],
            company_name=j["company_name"],
            title=j["title"],
            url=j.get("url", ""),
            published_at=_parse_iso(j.get("published_at")),
            company_url=j.get("company_url"),
        ))
    return out


def save_raw(postings: Iterable[JobPosting], path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([p.to_dict() for p in postings], fh, indent=2)
