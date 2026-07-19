"""
Offline tests for the scoring logic. No network required.

Run:  python -m pytest tests/ -v     (or: python tests/test_scoring.py)
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import build_accounts  # noqa: E402
import collect_jobs    # noqa: E402
import config          # noqa: E402
import score           # noqa: E402
from schema import Account  # noqa: E402

NOW = datetime(2026, 7, 14, tzinfo=timezone.utc)
FIXTURE = os.path.join(os.path.dirname(__file__), "..", "data", "fixtures", "sample_jobs.json")


def _accounts():
    postings = collect_jobs.load_fixture(FIXTURE)
    return build_accounts.build(postings, now=NOW)


def test_irrelevant_titles_dropped():
    accts = {a.company_name for a in _accounts()}
    assert "Irrelevant Widgets Inc" not in accts, "forklift operator must be filtered out"


def test_recency_beats_staleness():
    accts = {a.company_name: a for a in _accounts()}
    # Same role weight (1.0 RevOps), but one posting is months older.
    assert accts["Example Analytics Co"].timing_score > accts["Stale Signal Inc"].timing_score


def test_posting_volume_is_capped():
    # Example Analytics Co has 4 relevant postings; only MAX_POSTINGS_COUNTED
    # should contribute, so timing cannot exceed 100.
    accts = {a.company_name: a for a in _accounts()}
    assert accts["Example Analytics Co"].timing_score <= 100.0


def test_missing_date_does_not_reward_recency():
    accts = {a.company_name: a for a in _accounts()}
    # No Date Corp: single 0.7 role, treated as one half-life old ->
    # 0.7 * 0.5 = 0.35, at full contribution for the best posting -> 35.0
    expected = round(min(0.7 * 0.5 * config.POSTING_CONTRIBUTIONS[0], 1.0) * 100, 1)
    assert accts["No Date Corp"].timing_score == expected


def test_single_fresh_role_scores_in_a_useful_range():
    """One fresh top-weight role used to score 33/100 because timing was
    normalized against three postings. That squashed the load-bearing signal
    into a 0-30 band while fit and maturity used the full 0-100."""
    from schema import JobPosting
    p = JobPosting(source="s", source_id="1", company_name="Fresh Co",
                   title="Head of Revenue Operations", url="", published_at=NOW)
    acct = build_accounts.build([p], now=NOW)[0]
    assert acct.timing_score == 100.0

    # A realistic case: 0.9-weight role posted 13 days ago.
    p2 = JobPosting(source="s", source_id="2", company_name="Real Co",
                    title="Analytics Engineer", url="",
                    published_at=NOW - timedelta(days=13))
    acct2 = build_accounts.build([p2], now=NOW)[0]
    assert 60.0 <= acct2.timing_score <= 75.0, acct2.timing_score


def test_extra_postings_add_diminishing_credit():
    from schema import JobPosting

    def p(i, title):
        return JobPosting(source="s", source_id=str(i), company_name="Multi Co",
                          title=title, url="", published_at=NOW)

    one = build_accounts.build([p(1, "Analytics Engineer")], now=NOW)[0].timing_score
    two = build_accounts.build([p(1, "Analytics Engineer"), p(2, "Data Engineer")],
                               now=NOW)[0].timing_score
    assert two > one, "a second open role should raise timing"
    assert two <= 100.0


def test_scores_bounded():
    for a in _accounts():
        assert 0.0 <= a.timing_score <= 100.0


def test_maturity_redistribution():
    # With no maturity, blended score must equal the timing/fit-only blend.
    a = Account(account_id="x", company_name="X", timing_score=80.0, fit_score=40.0,
                maturity_score=None)
    got = score.score_account(a)
    denom = config.WEIGHTS["timing"] + config.WEIGHTS["fit"]
    expected = round((config.WEIGHTS["timing"] / denom) * 80.0
                     + (config.WEIGHTS["fit"] / denom) * 40.0, 1)
    assert got == expected


def test_unmeasured_fit_is_not_scored_at_all():
    """Redistribution made abstaining a reward: five of the top six had fit=n/a
    and outranked Foxglove, which had every signal measured."""
    unmeasured = Account(account_id="a", company_name="A", timing_score=90.0,
                         fit_score=None, maturity_score=None)
    unmeasured.coverage["enriched"] = True
    measured = Account(account_id="b", company_name="B", timing_score=60.0,
                       fit_score=60.0, maturity_score=100.0)
    measured.coverage["enriched"] = True

    score.score_all([unmeasured, measured])
    assert unmeasured.external_intent_score is None, "no domain means no score"
    assert measured.external_intent_score is not None
    assert score.scored([unmeasured, measured]) == [measured]


def test_unscoreable_account_is_flagged_as_needing_a_domain():
    """It's a gap in our data, not a verdict on the company."""
    a = Account(account_id="a", company_name="A", timing_score=90.0, fit_score=None)
    a.coverage["enriched"] = True
    score.score_all([a])
    assert a.coverage["needs_domain"] is True


def test_measured_zero_fit_still_scores():
    """We looked and found no tools. That's a real finding, so it ranks."""
    a = Account(account_id="a", company_name="A", timing_score=92.0,
                fit_score=0.0, maturity_score=16.0)
    a.coverage["enriched"] = True
    score.score_all([a])
    assert a.external_intent_score is not None


def test_signals_used_is_recorded():
    a = Account(account_id="a", company_name="A", timing_score=60.0,
                fit_score=20.0, maturity_score=None)
    a.coverage["enriched"] = True
    score.score_all([a])
    assert a.coverage["signals_used"] == ["timing", "fit"]


def test_absent_maturity_still_redistributes():
    """A company genuinely having no public org is a real finding, unlike a
    domain we simply failed to resolve."""
    a = Account(account_id="a", company_name="A", timing_score=60.0,
                fit_score=40.0, maturity_score=None)
    denom = config.WEIGHTS["timing"] + config.WEIGHTS["fit"]
    expected = round((config.WEIGHTS["timing"] / denom) * 60.0
                     + (config.WEIGHTS["fit"] / denom) * 40.0, 1)
    assert score.score_account(a) == expected


def test_domain_shaped_names_are_used_directly():
    """"Oscilar.com" became "oscilarcom.com" and lost its whole fit signal."""
    import enrich_techstack
    assert enrich_techstack.guess_domain("Oscilar.com") == "oscilar.com"
    assert enrich_techstack.guess_domain("IPinfo.io") == "ipinfo.io"
    assert enrich_techstack.guess_domain("Foxglove") == "foxglove.com"


def test_maturity_used_when_present():
    a = Account(account_id="y", company_name="Y", timing_score=80.0, fit_score=40.0,
                maturity_score=100.0)
    got = score.score_account(a)
    w = config.WEIGHTS
    expected = round(w["timing"] * 80 + w["fit"] * 40 + w["maturity"] * 100, 1)
    assert got == expected


def test_full_score_bounded():
    a = Account(account_id="z", company_name="Z", timing_score=100.0, fit_score=100.0,
                maturity_score=100.0)
    assert score.score_account(a) == 100.0


# --- regressions from the first live run -----------------------------------

def test_duplicate_postings_counted_once():
    """TELUS topped the first live board on 3 copies of one req."""
    from schema import JobPosting

    def posting(i):
        return JobPosting(source="remotive", source_id=f"id-{i}",
                          company_name="Dupe Corp", title="Online Data Analyst Canada",
                          url="", published_at=NOW)

    deduped = collect_jobs.dedupe([posting(1), posting(2), posting(3)])
    assert len(deduped) == 1

    one = build_accounts.build([posting(1)], now=NOW)[0]
    three = build_accounts.build(collect_jobs.dedupe([posting(1), posting(2), posting(3)]),
                                now=NOW)[0]
    assert one.timing_score == three.timing_score


def test_dedupe_is_per_company_not_global():
    from schema import JobPosting

    a = JobPosting(source="s", source_id="1", company_name="Alpha",
                   title="Analytics Engineer", url="", published_at=NOW)
    b = JobPosting(source="s", source_id="2", company_name="Beta",
                   title="Analytics Engineer", url="", published_at=NOW)
    assert len(collect_jobs.dedupe([a, b])) == 2


def test_recruiters_and_job_boards_blocked():
    """JobsInMass.com made the first live top ten. It hires for other people."""
    assert build_accounts.is_blocked("JobsInMass.com")
    assert build_accounts.is_blocked("Acme Recruiting")
    assert build_accounts.is_blocked("Bright Staffing")


def test_blocklist_does_not_catch_real_companies():
    """Whole-word matching, so 'jobs' must not eat 'Jobber'."""
    assert not build_accounts.is_blocked("Jobber")
    assert not build_accounts.is_blocked("Talentful")
    assert not build_accounts.is_blocked("Monda Labs")
    assert not build_accounts.is_blocked("Careerify Analytics")


def test_stated_url_beats_guessed_domain():
    from schema import JobPosting

    p = JobPosting(source="hn_whoishiring", source_id="1",
                   company_name="eFLY Marketplace Services GmbH",
                   title="Analytics Engineer", url="", published_at=NOW,
                   company_url="https://www.efly.io/careers")
    acct = build_accounts.build([p], now=NOW)[0]
    assert acct.domain == "efly.io"
    assert acct.coverage["domain_stated_by_source"] is True


def test_domain_guess_strips_legal_suffixes():
    import enrich_techstack
    assert enrich_techstack.guess_domain("eFLY Marketplace Services GmbH") == "eflymarketplace.com"
    assert enrich_techstack.guess_domain("Monda Labs") == "monda.com"
    assert enrich_techstack.guess_domain("Acme") == "acme.com"


def test_hn_company_name_parsing():
    from collect_jobs import _hn_company_name
    assert _hn_company_name("Acme | Senior Analytics Engineer | Remote | $150k") == "Acme"
    assert _hn_company_name("Acme (YC W21) - Data Engineer - NYC") == "Acme"
    # Trailing punctuation is stripped, so "Acme Inc." lands as "Acme Inc".
    assert _hn_company_name("Acme Inc. -- Data Engineer -- Berlin") == "Acme Inc"
    # Prose is not a company name.
    assert _hn_company_name("We are a fast growing team of engineers " * 5) == ""


def test_hn_parentheticals_stripped_not_emptied():
    """Stripping the URL but leaving the brackets gave us "Surge AI ( )"."""
    from collect_jobs import _hn_company_name
    assert _hn_company_name("Surge AI (https://surgehq.ai) | Data Platform") == "Surge AI"
    assert _hn_company_name("Yuzu Health (yuzu.health, Series A) | Data Engineer") == "Yuzu Health"
    assert _hn_company_name("CoPlane ( ) | Analytics Engineer") == "CoPlane"


def test_hn_prose_rejected_as_company():
    """"Hi all, I built a new searcher" became an account on the first run."""
    from collect_jobs import _hn_company_name
    assert _hn_company_name("Hi all, I built a new searcher | Data Analyst") == ""
    assert _hn_company_name("We are hiring a data engineer for our team now") == ""
    assert _hn_company_name("I built an analytics tool for teams everywhere") == ""
    # But real names, including long-ish ones, survive.
    assert _hn_company_name("Radical Numerics | Analytics") == "Radical Numerics"
    assert _hn_company_name("Connie Health") == "Connie Health"


def test_hn_uses_date_sorted_endpoint():
    """The /search endpoint ranks by relevance and returned the 2016 thread,
    which scored every account's timing at 0.0. Must be search_by_date."""
    assert config.HN_ALGOLIA_SEARCH.endswith("search_by_date")


def test_unenriched_accounts_are_not_scored():
    """An account nobody enriched has no measured signals to blend."""
    a = Account(account_id="a", company_name="A", timing_score=90.0, fit_score=None)
    a.coverage["enriched"] = False
    b = Account(account_id="b", company_name="B", timing_score=10.0, fit_score=5.0)
    b.coverage["enriched"] = True

    score.score_all([a, b])
    assert a.external_intent_score is None
    assert b.external_intent_score is not None
    assert score.scored([a, b]) == [b]


def test_unenriched_is_not_flagged_as_needing_a_domain():
    """We never got to it, which is different from having looked and failed."""
    a = Account(account_id="a", company_name="A", timing_score=90.0, fit_score=None)
    a.coverage["enriched"] = False
    score.score_all([a])
    assert a.coverage["needs_domain"] is False


def test_scored_accounts_rank_above_unscored():
    a = Account(account_id="a", company_name="A", timing_score=90.0, fit_score=None)
    a.coverage["enriched"] = False
    b = Account(account_id="b", company_name="B", timing_score=10.0, fit_score=5.0)
    b.coverage["enriched"] = True

    ranked = score.score_all([a, b])
    assert ranked[0] is b


def test_rate_limit_is_not_reported_as_org_absent():
    """A 403 for quota means we couldn't look. It is not evidence of absence."""
    import enrich_github

    class FakeResp:
        status_code = 403
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": ""}

    try:
        enrich_github._raise_if_rate_limited(FakeResp())
    except enrich_github.RateLimited:
        return
    raise AssertionError("rate-limited response must raise, not return 'not found'")


def test_ordinary_403_is_not_treated_as_rate_limit():
    """A 403 with quota left is a real permission error, not a limit."""
    import enrich_github

    class FakeResp:
        status_code = 403
        headers = {"X-RateLimit-Remaining": "42"}

    enrich_github._raise_if_rate_limited(FakeResp())  # must not raise


def test_dormant_org_abstains_rather_than_scoring_zero():
    """Surge AI had a public org with nothing pushed in 90 days, scored 0.0,
    and ranked below companies with no GitHub at all."""
    import enrich_github
    dormant = {"org": "surgehq", "public_repos_seen": 3, "active_repos_90d": 0,
               "total_stars": 0, "languages": []}
    assert enrich_github._score(dormant) is None


def test_quiet_but_well_starred_org_still_counts():
    """No recent pushes but real reputation is still a maturity signal."""
    import enrich_github
    quiet = {"org": "famous", "public_repos_seen": 5, "active_repos_90d": 0,
             "total_stars": 4000, "languages": ["Go"]}
    assert enrich_github._score(quiet) is not None


def test_active_org_scores():
    import enrich_github
    active = {"org": "busy", "public_repos_seen": 10, "active_repos_90d": 8,
              "total_stars": 500, "languages": ["Python"]}
    assert enrich_github._score(active) == 100.0


def test_github_checked_defaults_false():
    a = Account(account_id="a", company_name="A")
    assert a.coverage["github_checked"] is False
    assert a.coverage["github_found"] is False


def test_hn_url_extraction_ignores_ats_and_socials():
    from collect_jobs import _hn_company_url
    raw = ('<a href="https://boards.greenhouse.io/acme/jobs/1">apply</a> '
           '<a href="https://www.acme.io">us</a>')
    assert _hn_company_url(raw, "") == "https://acme.io"


def test_ats_shortlinks_and_job_boards_rejected():
    """Baton and Chronograph both resolved to grnh.se, so we scored
    Greenhouse's tech stack twice and called it theirs."""
    from collect_jobs import _hn_company_url
    for ats in ("https://grnh.se/abc123",
                "https://recruiting.paylocity.com/recruiting/jobs/x",
                "https://devitjobs.uk/jobs/123",
                "https://acme.myworkdayjobs.com/careers",
                "https://jobs.ashbyhq.com/acme"):
        raw = f'<a href="{ats}">apply</a> <a href="https://realco.com">home</a>'
        assert _hn_company_url(raw, "") == "https://realco.com", ats


def test_no_company_url_when_only_ats_links_present():
    from collect_jobs import _hn_company_url
    assert _hn_company_url('<a href="https://grnh.se/x">apply</a>', "") is None


def test_front_subdomains_stripped_to_apex():
    """docs.ditto.live has no marketing stack on it; ditto.live does."""
    from collect_jobs import _hn_company_url
    raw = '<a href="https://docs.ditto.live/start">docs</a>'
    assert _hn_company_url(raw, "") == "https://ditto.live"
    # A real subdomain that isn't a known front is left alone.
    raw2 = '<a href="https://eu.acme.com">site</a>'
    assert _hn_company_url(raw2, "") == "https://eu.acme.com"


def test_generic_single_word_names_are_not_guessable():
    """Tower -> tower.com "verified" because tower is on tower.com. Circular."""
    import enrich_techstack as e
    for generic in ("Tower", "Baton", "Kadoa", "String", "Chronograph"):
        assert e.is_guessable(generic) is False, generic


def test_distinctive_names_are_guessable():
    import enrich_techstack as e
    assert e.is_guessable("Connie Health") is True      # two words
    assert e.is_guessable("DoubleVerify") is True       # camelCase
    assert e.is_guessable("Oscilar.com") is True        # already a domain
    assert e.is_guessable("Beautiful.ai") is True
    assert e.is_guessable("Conservation Metrics") is True


def test_legal_suffix_does_not_make_a_name_guessable():
    """"Tower Inc" is still just Tower."""
    import enrich_techstack as e
    assert e.is_guessable("Tower Inc") is False
    assert e.is_guessable("Baton LLC") is False


def test_guessed_domain_must_name_the_company():
    """baton.com might be a different Baton. Scoring a stranger's tech stack
    and attributing it to the prospect is the Greenhouse bug in disguise."""
    import enrich_techstack
    right = "<title>Baton | Freight ops</title><body>Baton helps teams</body>"
    wrong = "<title>Acme Widgets</title><body>We sell widgets</body>"
    assert enrich_techstack.verify_domain("Baton", right) is True
    assert enrich_techstack.verify_domain("Baton", wrong) is False


def test_verification_requires_whole_word_match():
    """A substring test verified "Baton" against "Batonics Chemicals"."""
    import enrich_techstack
    assert enrich_techstack.verify_domain("Baton", "<title>Batonics Chemicals</title>") is False
    assert enrich_techstack.verify_domain("Ditto", "<title>Dittography Inc</title>") is False
    # But a real match still passes, punctuation and all.
    assert enrich_techstack.verify_domain("Baton", "<h1>Baton, Inc.</h1>") is True


def test_camelcase_name_verifies_against_its_own_homepage():
    """Anchoring on the longest token split DoubleVerify into double+verify,
    neither of which is a whole word on a page that says "DoubleVerify"."""
    import enrich_techstack
    html = "<title>DoubleVerify | Media measurement</title>"
    assert enrich_techstack.verify_domain("DoubleVerify", html) is True


def test_generic_token_alone_does_not_verify():
    """"Assura Protect" anchored on "protect", which matches half the web."""
    import enrich_techstack
    unrelated = "<title>SafeGuard Home Insurance</title><p>we protect your home</p>"
    assert enrich_techstack.verify_domain("Assura Protect", unrelated) is False
    real = "<title>Assura Protect</title>"
    assert enrich_techstack.verify_domain("Assura Protect", real) is True


def test_domain_shaped_name_verifies_on_its_label():
    import enrich_techstack
    assert enrich_techstack.verify_domain("Oscilar.com", "<title>Oscilar</title>") is True
    assert enrich_techstack.verify_domain("Beautiful.ai", "<h1>Beautiful.ai</h1>") is True


def test_verification_ignores_legal_suffixes():
    import enrich_techstack
    html = "<title>Oscilar</title>"
    assert enrich_techstack.verify_domain("Oscilar Technologies", html) is True


def test_baseline_tools_do_not_outweigh_category_tools():
    """GA and GTM appeared on 60% of accounts each. A stack of GA+GTM alone
    used to score fit=23.3, a third of fit's weight for owning a website."""
    import enrich_techstack
    baseline = enrich_techstack._match_signatures(
        "googletagmanager.com google-analytics.com", [], set())
    displacement = enrich_techstack._match_signatures("cdn.mxpnl.com", [], set())
    assert displacement > baseline * 3, (
        f"a competitor tool ({displacement}) must dominate GA+GTM ({baseline})")


def test_gtm_ids_found_and_capped():
    import enrich_techstack
    html = ('<script>(GTM-ABC1234)</script><script>GTM-XYZ9876</script>'
            '<script>GTM-QQQ1111</script>')
    ids = enrich_techstack.find_gtm_ids(html)
    assert "GTM-ABC1234" in ids
    assert len(ids) <= config.GTM_MAX_CONTAINERS


def test_tools_inside_gtm_container_are_detected():
    """The whole point: 8 of 20 companies showed GTM and nothing else."""
    import enrich_techstack

    container = 'var x="https://cdn.mxpnl.com/libs/mixpanel.js";var y="cdn.segment.com/a.js";'
    labels, points, _ = enrich_techstack.detect_tech("<html></html>")
    assert labels == [] and points == 0

    real = enrich_techstack._match_signatures(container, [], set())
    assert real > 0, "mixpanel and segment inside a container must be detected"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL  {name}: {exc}")
    print(f"\n{('all tests passed' if not failures else str(failures) + ' failing')}")
    sys.exit(1 if failures else 0)
