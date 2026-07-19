"""
Blend the three signals into a single external_intent_score.

Key decision: maturity is optional. When a GitHub org is not found (the common
case), maturity's weight is redistributed proportionally across timing and fit,
so an account is never penalized for being a non-technical company we couldn't
find on GitHub. An account's score only ever reflects the signals we actually
have for it.

    have maturity ->  0.55*timing + 0.30*fit + 0.15*maturity
    no maturity   ->  (0.55/0.85)*timing + (0.30/0.85)*fit
"""

from __future__ import annotations

import csv
import json

import config
from schema import Account


def signals_present(acct: Account) -> list[str]:
    """Which signals actually have a measurement for this account."""
    return [
        name for name, value in (
            ("timing", acct.timing_score),
            ("fit", acct.fit_score),
            ("maturity", acct.maturity_score),
        )
        if value is not None
    ]


def is_scoreable(acct: Account) -> bool:
    """An account needs a measured fit before it can be ranked.

    Redistributing a missing signal's weight assumes the missing signal would
    have agreed with the ones we have. That quietly rewards accounts we failed
    to measure: on the first run with redistribution, five of the top six had
    fit=n/a, and Connie Health -- the highest timing on the board at 92 -- sat
    at rank 9 because it had actually been measured and scored badly. Getting
    looked at could only hurt you.

    Fit is n/a when we could not resolve a domain, which is this pipeline
    failing, not a fact about the company. So those accounts are not ranked at
    all; they are reported as needing a domain, which is fixable work rather
    than a fake score. Maturity is different: a company genuinely having no
    public GitHub org is a real finding, and that absence still redistributes.
    """
    return acct.fit_score is not None


def score_account(acct: Account) -> float:
    """Blend the signals we measured, redistributing weight from any that
    abstained. Only ever called on accounts that pass is_scoreable.
    """
    w = config.WEIGHTS
    present = [
        (name, value) for name, value in (
            ("timing", acct.timing_score),
            ("fit", acct.fit_score),
            ("maturity", acct.maturity_score),
        )
        if value is not None
    ]
    denom = sum(w[name] for name, _ in present)
    if not present or denom == 0:
        return 0.0
    return round(sum((w[name] / denom) * value for name, value in present), 1)


def score_all(accounts: list[Account]) -> list[Account]:
    """Score the enriched accounts. Leave the rest unscored, on purpose.

    Enrichment is gated by timing (see pipeline.py), so most collected accounts
    are never enriched. Those have fit=0 because nobody fetched their homepage,
    not because they run no tools. Giving them a blended score would rank a
    "we didn't look" against a "we looked and found nothing", which are not the
    same claim. Unscored accounts sort below scored ones, ordered by timing.
    """
    for acct in accounts:
        if acct.coverage.get("enriched") and is_scoreable(acct):
            acct.external_intent_score = score_account(acct)
            acct.coverage["signals_used"] = signals_present(acct)
            acct.coverage["needs_domain"] = False
        else:
            acct.external_intent_score = None
            acct.coverage["signals_used"] = []
            # Enriched but unscoreable means we looked and couldn't find a
            # domain. That is a to-do, not a verdict.
            acct.coverage["needs_domain"] = bool(
                acct.coverage.get("enriched") and acct.fit_score is None
            )

    accounts.sort(
        key=lambda a: (
            a.external_intent_score is not None,
            a.external_intent_score if a.external_intent_score is not None else a.timing_score,
        ),
        reverse=True,
    )
    return accounts


def scored(accounts: list[Account]) -> list[Account]:
    return [a for a in accounts if a.external_intent_score is not None]


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------
def write_json(accounts: list[Account], path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([a.to_dict() for a in accounts], fh, indent=2)


def write_merge_ready_csv(accounts: list[Account], path: str) -> None:
    """Flat CSV whose columns are shaped to slot into the What Sales Sees
    account table. account_id / company_name / domain are the join keys;
    external_intent_score is the one new column a warehouse would consume."""
    cols = [
        "account_id",
        "company_name",
        "domain",
        "timing_score",
        "fit_score",
        "maturity_score",
        "external_intent_score",
        "signals_used",
        "enriched",
        "needs_domain",
        "open_role_count",
        "tech_detected",
        "github_org",
        "github_checked",
        "github_found",
        "domain_found",
        "collected_at",
    ]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(cols)
        for a in accounts:
            writer.writerow([
                a.account_id,
                a.company_name,
                a.domain or "",
                a.timing_score,
                "" if a.fit_score is None else a.fit_score,
                "" if a.maturity_score is None else a.maturity_score,
                "" if a.external_intent_score is None else a.external_intent_score,
                "|".join(a.coverage.get("signals_used", [])),
                a.coverage.get("enriched", False),
                a.coverage.get("needs_domain", False),
                len(a.open_roles),
                "|".join(a.tech_detected),
                (a.github or {}).get("org", ""),
                a.coverage.get("github_checked", False),
                a.coverage.get("github_found", False),
                a.coverage.get("domain_found", False),
                a.collected_at or "",
            ])
