"""
Run the whole external-intent pipeline end to end.

  collect job postings  ->  build accounts + timing
     ->  enrich fit (homepage tech)  ->  enrich maturity (github, partial)
        ->  blend into external_intent_score  ->  write outputs

Usage:
    # live run (needs open network; this is the real one)
    python src/pipeline.py

    # offline logic check against the committed fixture
    python src/pipeline.py --fixture data/fixtures/sample_jobs.json

    # cap enrichment while iterating (only enrich the top N accounts)
    python src/pipeline.py --enrich-limit 25
"""

from __future__ import annotations

import argparse
import os
import time

import build_accounts
import collect_jobs
import enrich_github
import enrich_techstack
import score

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "output")


def main() -> None:
    ap = argparse.ArgumentParser(description="Plait external-intent pipeline")
    ap.add_argument("--fixture", help="load postings from a fixture instead of the live APIs")
    ap.add_argument("--enrich-limit", type=int, default=None,
                    help="only enrich the top N accounts (by timing) to save time/rate limit")
    ap.add_argument("--skip-github", action="store_true", help="skip the GitHub maturity signal")
    args = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    started = time.monotonic()

    # 1. collect
    if args.fixture:
        print(f"[pipeline] loading fixture {args.fixture}")
        postings = collect_jobs.load_fixture(args.fixture)
    else:
        postings = collect_jobs.collect_all()
        collect_jobs.save_raw(postings, os.path.join(OUT_DIR, "raw_postings.json"))

    # 2. accounts + timing. build() returns them sorted by timing, which is
    #    what gates enrichment below.
    accounts = build_accounts.build(postings)

    # 3+4. Enrichment is the expensive part: one homepage fetch and up to three
    #      GitHub probes per account. Timing is the primary signal and it is
    #      free, so we let it decide who is worth enriching. Only the accounts
    #      that clear that gate get a blended score.
    enrich_techstack.enrich(accounts, limit=args.enrich_limit)
    if not args.skip_github:
        enrich_github.enrich(accounts, limit=args.enrich_limit)

    # 5. blend + rank (unenriched accounts stay unscored, see score.score_all)
    score.score_all(accounts)
    ranked = score.scored(accounts)

    # 6. write outputs
    json_path = os.path.join(OUT_DIR, "accounts.json")
    csv_path = os.path.join(OUT_DIR, "accounts_merge_ready.csv")
    score.write_json(accounts, json_path)
    score.write_merge_ready_csv(accounts, csv_path)

    # 7. console summary
    enriched = [a for a in accounts if a.coverage.get("enriched")]
    print(f"\n[funnel] {len(accounts)} collected -> {len(enriched)} enriched "
          f"(top {args.enrich_limit or 'all'} by timing) -> {len(ranked)} scored")
    if not ranked:
        no_domain = sum(1 for a in enriched if a.fit_score is None)
        if no_domain:
            print(f"nothing scored: no domain resolved for any of the {no_domain} "
                  f"enriched accounts, so fit was never measured. If you are running "
                  f"--fixture offline, that is expected: homepages need network.")
        else:
            print("nothing scored: no accounts were enriched")
    else:
        print("\n=== top 10 scored accounts by external_intent_score ===")
        for a in ranked[:10]:
            fit = " n/a" if a.fit_score is None else f"{a.fit_score:5}"
            mat = " n/a" if a.maturity_score is None else f"{a.maturity_score:5}"
            print(f"{a.external_intent_score:5}  {a.company_name[:30]:30}  "
                  f"timing={a.timing_score:5} fit={fit} maturity={mat}")
        print("\nn/a means the signal abstained (nothing measured), not zero. "
              "See signals_used in the CSV.")
        needs_domain = [a for a in accounts if a.coverage.get("needs_domain")]
        if needs_domain:
            print(f"\n{len(needs_domain)} enriched accounts could not be scored because no "
                  f"domain resolved. Not a verdict on them, a gap in our data:")
            for a in sorted(needs_domain, key=lambda x: x.timing_score, reverse=True)[:8]:
                if a.coverage.get("name_too_generic_to_guess"):
                    why = "name too generic to guess, post stated no URL"
                elif a.coverage.get("domain_guess_rejected"):
                    why = "guessed domain didn't name the company"
                else:
                    why = "homepage did not load"
                print(f"   timing={a.timing_score:5}  {a.company_name[:26]:26} ({why})")

        unenriched = len(accounts) - len(ranked) - len(needs_domain)
        if unenriched > 0:
            print(f"\n{unenriched} more accounts were collected but not enriched, so they "
                  f"are unscored. Raise --enrich-limit to score more.")
    print(f"\nwrote {json_path}")
    print(f"wrote {csv_path}")
    print(f"total run time: {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
