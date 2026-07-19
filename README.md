# Plait External Intent

The first time I ran this pipeline, my top account was a hospital. Second was a German metals holding company. Third was a job board, which sells job listings and does not buy analytics software.

673 postings went in on that run and 7 companies came out. The code worked fine and the companies were real. But almost none of them would ever buy what I was selling (Plait - a SaaS analytics tool).

[What Sales Sees](https://github.com/IfeomaOrika/what-sales-sees), my last project, captures product usage, scores it, and routes the result into HubSpot. It works, but the usage is invented. There were no real users, so I generated the signups and clicks myself.

That shows the scoring logic runs. It doesn't show the approach works on real companies I don't control, and that is the part worth proving.

So this project uses only real public data, with real companies, dated job posts, real tech stacks, and real GitHub orgs. The only invented thing in this repo is Plait, the SaaS analytics product I score these accounts against.

Below I break down what the pipeline collects, how each signal is scored, where it still gets things wrong, and when you should not use this approach at all.

## What a good run looks like

An account is worth calling when two things are true at the same time.

1. The company is hiring someone to work on analytics, which means budget is moving right now.
2. It already pays for a product analytics tool, which means it has bought into the category and just has to be switched rather than convinced.

From my successful run:

- Foxglove is hiring a Data Platform engineer and runs PostHog.
- Surge AI is hiring the same role and runs Amplitude.
- Connie Health has the strongest hiring signal on the board and runs Heap.

All three posted those jobs in the last two weeks. All three already pay for a tool Plait would have to displace. That is the list this exists to produce.

There are 51 tests in this repo. Most of them are here because something shipped broken first.

## The three signals I used

| Signal | The question it answers | Where it comes from | Main tradeoff |
|---|---|---|---|
| **Timing** (weight: 55%) | Is this company spending on analytics right now? | Dated job posts for analytics and RevOps roles | A job post proves they spend on the problem. It doesn't prove they want a new tool, or that anything is wrong with their current one. |
| **Fit** (weight: 30%) | Do they already care about the problem Plait solves? | Tools on the company homepage and inside its Google Tag Manager container | Only sees what ships in the HTML, so a JavaScript-rendered site looks empty. |
| **Maturity** (weight: 15%) | Could they self-serve a technical tool? | Public GitHub org activity | Depends on finding a public GitHub org, which most companies outside the tech space don't have. |

The percentages are how much each signal counts toward an account's final score. Timing leads because it is the only one of the three with a date on it. Fit and maturity support it. You can change all three in `config.py`.

## How the pipeline works

```
collect job posts  ->  group into accounts + score timing
   ->  enrich the top N by timing (homepage, GTM container, GitHub)
      ->  blend into external_intent_score  ->  ranked CSV + JSON
```

Job posts come from [Hacker News "Who is hiring?"](https://news.ycombinator.com/submitted?id=whoishiring) via the free Algolia API, plus [Remotive](https://remotive.com/api/remote-jobs) and [RemoteOK](https://remoteok.com/api). All three hand back public JSON, so there's no scraping.

## Timing: is this company spending right now?

**What it measures**

A dated job post is a public, timestamped statement that a company is spending money on this problem. For instance, "Head of Revenue Operations" means somebody now owns the budget. "Analytics Engineer" means somebody is building the stack.

**How it's scored**

A post's score comes from two things: how senior the role is, and how recently it went up.

Seniority is captured by a role weight, a number between 0 and 1 that I give each title based on how strong a buying signal it is.

- A Head of Revenue Operations gets 1.0, because that is the person who controls the analytics budget.
- An Analytics Engineer or Data Engineer gets 0.9, because they build the stack even if they don't sign off on the purchase.
- A Data Analyst gets 0.5, because they use analytics but rarely decide what the company buys.

The full list lives in `src/config.py`.

Recency then reduces that weight as the post ages, on a 30 day half-life. That means a post is worth its full weight the day it goes up, half as much 30 days later, a quarter as much after 60 days, and so on down. In code:

```
value = role_weight * 0.5 ** (age_days / 30)
```

I multiply the result by 100 so the score lands on a 0 to 100 scale instead of a decimal. So a Head of RevOps posted today has a weight of 1.0 and no age, and scores 100. The same role posted 75 days ago has decayed to about 0.18, and scores 18. A three month old req is weak evidence the role is still open, and the decay is what builds that in.

A company that posts more than one relevant role should count for more, since a company hiring three data people is scaling harder than one hiring a single analyst. So the extra posts add to the score, but each one adds less than the last: the strongest counts in full, the second at 30%, the third at 15%, and the rest are ignored. Without that taper, one company posting ten jobs would top the board on sheer volume, which is not the same thing as strong intent.

**What it misses**

A job post is intent to spend on the problem, not intent to buy a tool. A company hiring three data engineers might be about to build the thing themselves.

I only see companies that post to the three boards I read. Hacker News skews heavily toward startups, which is why it is the primary source, but a company that hires through a recruiter or its own careers page is invisible here.

A post with no date is treated as one half-life old. It still counts, it just earns no recency.

## Fit: do they already care about this problem?

**What it measures**

Whether the company already pays for tools in this category. That comes in two ways and they are not worth the same.

- Segment and HubSpot mean the company invests in data and marketing infrastructure.
- Mixpanel, Amplitude, Heap, PostHog and Pendo mean something better: they have already bought product analytics, so they have to be switched rather than convinced.

**How it's scored**

Every tool I find on a company's site adds points. I total them, cap the total at 60, and scale that to a 0 to 100 fit score. The points reflect how much each tool tells me:

- Competitor product analytics (Mixpanel, Amplitude, Heap, PostHog, Pendo): 30. They already bought into this category, so Plait would be a switch, not a first sale.
- Segment 25, HubSpot 20. Data and marketing spend, but these tools are not a rival to Plait.
- Marketo 15, Hotjar 8.
- Google Analytics 3, Tag Manager 2.

The last two score almost nothing on purpose. Each one showed up on 60% of the accounts I scored, and a tool that common can't separate one company from the next. It just means they have a website. I had them higher at first, and twelve companies running only GA and GTM scored 23 out of 100 for it, so I cut them down.

**Reading the tag manager**

My first homepage scan didn't work. When I ran it across twenty SaaS companies, it came back with only three analytics tools in total: PostHog on one company, Amplitude on another, Google Analytics on a third. That didn't make sense, because twenty growing software companies run far more analytics than that between them, so the tools had to be there and the scan had to be missing them.

They were hidden inside Google Tag Manager. Rather than load each analytics tool directly, most of these companies load a single piece of GTM code, and GTM then pulls in the real tools, Mixpanel, Heap, HubSpot and the rest, but only once the page is running in a live browser. My scan reads the raw HTML and never runs it, so at that moment none of those tools exist on the page yet. All it can see is GTM itself.

The fix is to go straight to the source. Every GTM setup has a public configuration file that lists the tools it loads, and the pipeline now fetches that file whenever it sees GTM on a page:

```
https://www.googletagmanager.com/gtm.js?id=GTM-XXXXXXX
```

There is nothing private about reading it. Your browser downloads the exact same file on every visit, because it needs that list to know which tools to fire. The pipeline just reads the list instead of running it, and matches the same tool signatures against what it finds.

That one change is what made fit usable. Reading containers surfaced Heap on Connie Health and Mixpanel on Beautiful.ai, neither of which the homepage scan could see, and the number of companies already running a competitor's tool went from two to four out of twenty.

**What it misses**

The whole approach depends on the tools being visible in the page I download, and sometimes they aren't.

Some sites send an almost-empty page and then build the real content in your browser afterward, using JavaScript. Since I read the page as it arrives and never run that JavaScript, those sites look blank to me, and a company that actually runs five tools gets a fit of 0. Radical Numerics is the example sitting in the current output.

The rest comes down to how detection works. I match each tool against a fixed list of known fingerprints (`TECH_SIGNATURES` in the code), so I only find tools I already know how to recognize. A tool that runs on the company's own servers never puts anything on the page I fetch, and a company can route a tool through its own domain to get past ad blockers, which hides the vendor's fingerprint from me.

So a fit of 0 doesn't prove a clean stack. It can also mean I couldn't see what's there.

## Maturity: can they self-serve a technical tool?

**What it measures**

Whether a company is technical enough to adopt a self-serve tool on its own, without a sales engineer walking them through it. I get at that through the company's public GitHub activity. A company that ships code in the open is signaling real engineering depth, and that is the kind of company most likely to sign up for Plait, try it, and wire it in without hand-holding.

**How it's scored**

Two things make up the score, and together they add to 100.

The bigger part is recent activity, worth up to 80 points. I count how many of the org's repositories have been pushed to in the last 90 days. Five or more recently updated repos earns the full 80, and fewer earns proportionally less. A team shipping code this quarter is more clearly a live, technical team than one whose repos have sat untouched for a year.

The smaller part is reputation, worth up to 20 points, from the org's total stars. Five hundred stars earns the full 20. It is the smaller slice on purpose: stars reward past popularity, while recent activity shows what is happening now, and now is the better signal.

One case gets handled separately. If an org has pushed nothing in 90 days and has under 50 stars, it scores no signal at all rather than a zero.

Surge AI is the example: it has a public org, but it has been quiet for months. Scoring that a flat 0 pushed it below companies with no GitHub presence at all, which is backwards, because plenty of strong engineering teams just don't build in public. A neglected org tells me nothing, so it abstains instead of voting against the account.

**What it misses**

Coverage is partial, and worse, it is biased. The last run found orgs for 19 of 25 accounts, which sounds strong until you remember where those accounts came from: Hacker News, about the most GitHub-friendly crowd there is. Against a normal B2B list, where plenty of good-fit companies have no public code, expect far lower coverage.

There is also a ceiling on how much I can check at once. Without a login token, GitHub allows only 60 requests an hour, and each account uses about four of them, so I run out after roughly 15 accounts. Setting a `GITHUB_TOKEN` raises that to 5,000 an hour. Without one, the rest of the accounts go unchecked, and the output says exactly that: they are marked unchecked, not marked as having no org.

## When a signal can't be measured

A signal can be blank for two very different reasons, and this is the one distinction I would defend hardest:

- **I looked and found nothing.** I fetched the homepage and it ran no tools. That is a real result.
- **I couldn't look at all.** I never found the company's website, so I never fetched a page. That is not a result, it is a gap.

Treating those the same broke an early version. It filled in the blanks by leaning harder on whatever signals were left, so an account with great timing and a blank fit got judged on timing alone and shot to the top, rewarded for the fact that I never managed to check it.

Connie Health showed the problem. It had the best hiring signal on the board but ranked ninth, because it was one of the few I actually measured on fit, and it scored low. The accounts above it simply hadn't been checked. Being looked at could only hurt you.

So now the two blanks are handled by why they happened:

- **No website found, so I don't score the account.** I can't judge fit without a page, so instead of guessing I set it aside on a "come back to this" list with the reason:

```
6 enriched accounts could not be scored because no domain resolved.
   timing= 77.4  Baton            (name too generic to guess, post stated no URL)
   timing= 73.9  Radical Numerics (guessed domain didn't name the company)
   timing= 47.0  City of Hope     (homepage did not load)
```

- **No public GitHub, so I still score the account.** Plenty of real companies just don't put code online. That is a fact about them, not a gap in my data, so I score them on the signals I do have.

Every account also carries a `signals_used` field, so you can always see which signals went into its score.

## Run it

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# raises GitHub from 60 requests an hour to 5,000. Not optional in practice.
export GITHUB_TOKEN=ghp_your_token_here

# the real run
python src/pipeline.py --enrich-limit 25
```

Create the token at [github.com/settings/tokens](https://github.com/settings/tokens) and tick no permission boxes. It only reads public data.

`--enrich-limit` caps how many accounts get enriched, taken in timing order. 25 takes about 39 seconds. Leave it off to enrich everything and wait longer.

To check the scoring logic without touching the network:

```bash
python src/pipeline.py --fixture data/fixtures/sample_jobs.json --skip-github
```

That run deliberately scores nothing. Fetching homepages needs network, so fit is never measured, and without fit an account isn't scoreable. It still exercises the collection, timing and dedupe logic, which is the point of it.

## Reading the output

Two files land in `data/output/`. The CSV is flat and built to be joined onto other tables. It carries `account_id`, `company_name` and `domain` as join keys, matched to the account table in What Sales Sees, so the two pipelines can be merged into one score later without reworking either.

The JSON keeps the evidence, so any score can be traced back to what produced it:

```json
{
  "company_name": "Foxglove",
  "domain": "foxglove.dev",
  "external_intent_score": 68.3,
  "timing_score": 65.1,
  "fit_score": 58.3,
  "maturity_score": 100.0,
  "open_roles": [
    {
      "title": "Data Platform",
      "url": "https://news.ycombinator.com/item?id=48752640",
      "published_at": "2026-07-01T20:25:12+00:00",
      "role_weight": 0.9
    }
  ],
  "tech_detected": ["Google Tag Manager", "PostHog", "Google Analytics"],
  "github": {"org": "foxglove", "active_repos_90d": 30, "total_stars": 1594},
  "coverage": {"signals_used": ["timing", "fit", "maturity"], "github_checked": true}
}
```

No part of that score is a black box. The 68.3 comes from a job post with a date on it, three tools I can name, and a GitHub org you can go look at.

## Tune the judgment

Everything that encodes an opinion is in `src/config.py`:

- `ROLE_WEIGHTS` decides which job titles count and how much
- `HALF_LIFE_DAYS` decides how fast a post goes stale
- `POSTING_CONTRIBUTIONS` decides what a second and third open role are worth
- `TECH_SIGNATURES` decides which tools signal fit and which count as displacement
- `WEIGHTS` sets the blend between timing, fit and maturity

If you disagree with a score, that is the file to argue with. These numbers are judgment, not measurement, and I would rather they sit in one place where you can see them than be buried in the code.

## Where it still gets things wrong

**It has no idea what a company sells.** Conservation Metrics is a nonprofit with an active GitHub org and a real data hire, so it earns a good score honestly and will never buy Plait. City of Hope is a hospital. Nothing here reads what a company does for money, so narrowing the list to companies that would actually buy is still manual work.

**Single-word company names can't be resolved.** "Tower" guesses tower.com, and the word tower is obviously on tower.com, so verifying it that way is circular. Names like Tower, Baton and Kadoa get held back unless the post states a URL. That drops real single-word brands like Scribd too. Telling Scribd from Tower needs a dictionary, and a wrong company in the top ten is worse than a missing one.

**Company names come out of freeform text.** Hacker News posts are prose, so names get parsed from lines like `Acme | Analytics Engineer | Remote`. It handles the common shapes and it will mangle unusual ones.

**Sites that build themselves in the browser stay invisible.** If a homepage arrives empty and fills in with JavaScript, there is nothing for me to read, so both tool detection and name verification fail.

## Don't use this if you:

- Need coverage of companies that don't post to Hacker News, Remotive or RemoteOK. This sees a slice, not a market.
- Sell to a market where your buyer isn't recognizable from a job title. The timing signal assumes you can name the role they hire.
- Need a real technographic profile. Fit is a hint built from signature matching, not a scan.
- Want to predict conversion. This scores intent. There is no outcome data behind it, and since Plait is fictional there could not be. It demonstrates signal design and reasoning.

## Tests and layout

```bash
python tests/test_scoring.py      # no network needed
```

51 tests, covering recency decay, posting volume, dedupe, the recruiter blocklist, name guessability, domain verification, GTM container reading, the abstention rules, rate limit handling, and the blend.

Most are regression tests with a real failure behind them. `test_rate_limit_is_not_reported_as_org_absent` exists because that bug reported 0 of 25 orgs found when the real answer was 19.

```
src/
├── config.py            # every tunable judgment
├── schema.py            # JobPosting + Account (merge-ready)
├── collect_jobs.py      # HN Who is hiring, Remotive, RemoteOK, dedupe
├── build_accounts.py    # posts -> accounts + timing, recruiter blocklist
├── enrich_techstack.py  # homepage + GTM container -> fit
├── enrich_github.py     # org activity -> maturity, rate limit handling
├── score.py             # blend + merge-ready output
└── pipeline.py          # orchestrator
```

See [`docs/WHAT_BROKE.md`](docs/WHAT_BROKE.md) for the nine things that broke and what each one changed.

## License

MIT
