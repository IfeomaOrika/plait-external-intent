# What broke

Nine things that broke on real runs, and what each one changed. They are in the order they happened, because the sequence is the story: each fix exposed the next problem.

## 1. The account list came from the wrong population

First run: 673 job posts in, 7 companies out. The top three were a hospital, a German metals holding company, and a job board.

The code was fine. The problem was where I was fishing. I pulled from three general job boards, and Arbeitnow alone supplied 300 of the 673 posts. General boards carry every industry, so "companies hiring analytics roles" returned hospitals and manufacturers, none of which buy SaaS analytics.

I had argued that deriving the account list from data beats hand-picking companies, and I still think that is right. But deriving from the wrong population just gets you unbiased garbage. The fix was not to go back to a curated list, it was to fish where the population already matches: Hacker News "Who is hiring?", which is overwhelmingly startups and B2B SaaS.

**Verdict:** letting the data pick your accounts only helps if the data is drawn from the right pool. Otherwise you have automated your way to a worse list than you would have written by hand.

## 2. Sorting by relevance gave me job posts from 2016

After switching to Hacker News, every timing score came back 0.0. Accounts were being ranked entirely on fit and maturity, the two weakest signals.

The Algolia endpoint I was using sorts by relevance, not date. So when I asked for "Who is hiring?" threads, it handed me the most popular ones of all time: 2016, 2017 and 2020. Median post age was 3,450 days.

The decay math worked perfectly. A nine year old job post is worth nothing, so timing collapsed to zero across the board. The scoring was honest, I had fed it ancient data.

Fix: use `search_by_date`, sort newest first in my own code rather than trusting the API's order, and print each thread's date and age on every run. A guard now warns if the newest thread is more than 200 days old.

**Verdict:** when a signal reads zero everywhere, suspect the input before the logic. And print the provenance of your data on every run, because a silent wrong assumption is expensive.

## 3. A rate limit was recorded as "no GitHub org"

GitHub coverage dropped from 5 of 25 accounts to 0 of 25 between runs, with no code change to explain it.

Unauthenticated GitHub allows 60 requests an hour, and I was probing up to three org names per account, so 25 accounts could burn 75 requests. I had been rerunning while debugging, so I was rate limited.

The bug was that my code could not tell the two cases apart. A 403 for quota came back as `False` from the probe, which got written down as `github_found: false`, exactly like a company that genuinely has no public org. The coverage flag was lying.

With a token, the real number was 19 of 25. So the earlier "5 of 25" run was partly rate limited too, and some of those accounts had orgs all along.

Fix: a `RateLimited` exception, a budget check before the run starts, and a separate `github_checked` flag so "no org" and "couldn't look" stay distinct in the output.

**Verdict:** if your pipeline cannot distinguish "I looked and found nothing" from "I couldn't look," every coverage number you report is unreliable. This is the bug that made me take the whole missing data question seriously.

## 4. A tech detector I could not trust

Across twenty real SaaS companies, homepage scanning found three analytics tools in total. PostHog once, Amplitude once, Google Analytics once. Meanwhile 11 of 20 ran Google Tag Manager and 8 ran nothing else visible.

Twenty growing software companies do not run three analytics tools between them. GTM loads the real tools at runtime, and since I fetch raw HTML and never execute JavaScript, everything behind the tag manager was invisible.

So I added a step: when a page has GTM, fetch the container's public configuration file and match vendor names inside it. It looked like a win. It surfaced Heap on Connie Health and Mixpanel on Beautiful.ai, and displacement targets went from 2 to 4 out of 20.

Then I checked the names by hand, and two of the four were false. Beautiful.ai's container held `hasMixpanel:false`, meaning Mixpanel was present as a switched-off template tag, not a running tool. Connie Health had no Heap on it at all. A GTM container carries multi-vendor tag templates, so a vendor's name sits in the text even when the tag is disabled, and substring matching cannot tell "enabled" from "mentioned."

The tools that verified as real told the rest of the story. Amplitude on Surge AI was a live `amplitude.init` with an API key, and PostHog on Foxglove was a live `posthog.init`. Both were direct snippets in the page, and neither needed the container. Every confirmed detection came from the page, and every false one came from the container.

Fix: remove container reading. Detection reads the homepage HTML only. Tools fired solely through GTM are now a known blind spot, which I accept, because a false displacement target is worse than a missed one.

**Verdict:** a detector that cannot tell "configured and running" from "present in the code" is not measuring what you think. Verify its output against ground truth before you trust a single number it produces, and be most suspicious when it hands you the result you wanted.

## 5. Half the fit signal was measuring whether a company owns a website

Even with tools detected, the scores did not discriminate. Google Analytics turned up on 60% of scored accounts and Tag Manager on 60%. Twelve of twenty companies had those two and nothing else.

At 8 and 6 points, that combination scored 23 out of 100. Nearly a quarter of the fit signal for having a website.

Fix: GA down to 3, GTM down to 2. The same twelve now score 8, and the tools that actually indicate category investment dominate the range.

**Verdict:** a signal present in 60% of your population is not a signal, it is background. Check prevalence before you assign weight.

## 6. Missing data became a reward

This is the one I would defend hardest, and the one I got wrong twice in opposite directions.

The first version scored an unmeasurable fit as 0, which treated "I couldn't find their website" as "they run no tools." That put Tower and Conservation Metrics in the top ten on a signal nobody had measured.

So I made missing signals abstain and redistributed their weight across the signals that remained. That broke it the other way. Redistribution assumes the missing signal would have agreed with the ones you have, so an account with strong timing and unmeasured fit got scored on timing alone, at full weight, and rose to the top.

The evidence: five of the top six accounts had `fit=n/a`. Connie Health, with the highest timing on the board at 90, sat at rank nine, because it was one of the few actually measured and it scored badly. Getting looked at could only hurt you.

Fix: handle the two kinds of missing by cause. No domain means my pipeline failed, so the account is not scored at all and goes on a `needs_domain` list. No GitHub org is a real fact about the company, so that one still redistributes.

**Verdict:** missing data is uncertainty, not a value. Scoring it zero and redistributing it both quietly assign it a value, and both distort the ranking. The honest move is to say you don't know.

## 7. A verification check that could not fail

When a job post does not state a URL, I guess the domain from the company name, then verify by checking that the name appears on the page.

For "Tower" that guesses tower.com, and the word tower is on tower.com, so it passes. But that only proves the site is called Tower, not that it is the Tower that posted the job. Same for Baton, and for Chronograph, which is a watch term and may well have resolved to a watch site. All three scored fit=0, which is what landing on an unrelated page looks like.

Fix: only guess when the name is distinctive enough for the check to mean something, meaning it is already a domain (Oscilar.com), has two or more words (Connie Health), or is camelCase (DoubleVerify). Single common words need a stated URL or they are held back.

The cost is real. Single-word invented brands like Scribd get dropped too. Telling Scribd from Tower needs a dictionary, and I would rather lose a real account than put a stranger's company in the top ten.

**Verdict:** a check that cannot fail is not a check. If you derive a value and then verify it against itself, you have built a rubber stamp.

## 8. Scoring the applicant tracking system instead of the company

Baton and Chronograph both resolved to grnh.se. Connie Health resolved to recruiting.paylocity.com.

Those are Greenhouse and Paylocity, not the companies. I was fetching an applicant tracking system's page and scoring its tech stack as the prospect's. Two unrelated companies got identical fit scores because they were the same Greenhouse page.

I had blocked greenhouse.io and lever.co, but not Greenhouse's short link grnh.se, and not Paylocity or a dozen other ATS hosts.

Fix: a much wider blocklist of ATS and job board hosts, plus stripping front subdomains so docs.ditto.live collapses to ditto.live.

**Verdict:** blocklists fail silently and expensively. When one leaks you do not get an error, you get a confident wrong answer.

## 9. The heaviest signal was the weakest input

Timing carries 55% of the blend, but it was normalized against a ceiling of three postings, on the assumption that a typical company posts three ICP roles. Almost every Hacker News company posts exactly one.

So a fresh Data Platform req scored 22 out of 100. Timing sat in a 0 to 30 band while fit and maturity used the full 0 to 100 range. The signal I had called load-bearing was quietly the least influential thing on the board.

Fix: the best post now counts in full and extras taper, 30% then 15%. One fresh senior role lands near 70 and three saturate near 100.

**Verdict:** a weight only means something if the signals share a range. Check what your inputs actually produce before you trust the blend.

## Runtime

Runs took 3 to 7 minutes, almost all of it spent waiting. Enrichment ran one account at a time with a one second pause between unrelated hosts, so 25 accounts meant 25 sequential homepage fetches plus about 50 seconds of deliberate sleeping.

Enrichment now runs across 8 workers, with a pooled HTTP session per worker and the sleeps between different hosts removed. Each host still sees one or two requests, they were just being made one at a time. Runs finish in under a minute.

The sleeps that remain are the ones that matter: paging the same job API still pauses between calls.

## What is still wrong

The open problems are listed in the README under "Where it still gets things wrong." The largest by far is that nothing in this pipeline reads what a company sells, so a nonprofit with an active GitHub org and a real data hire scores well and will never buy. Fixing that is a fourth signal, not a tweak.
