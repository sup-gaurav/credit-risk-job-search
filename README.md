# Credit Risk Job Search System v1.0

A free, self-refreshing dashboard for senior credit risk modeling roles in India. A GitHub Actions workflow runs the search every four hours and on demand, scores every role, and publishes a static dashboard on GitHub Pages. No paid API, server or AI model is involved in a refresh.

**Dashboard:** https://sup-gaurav.github.io/credit-risk-job-search/

## What it does

Each scan runs in this order, so that the most productive steps are done before LinkedIn stops answering.

| Phase | What runs | Source |
| --- | --- | --- |
| 1 | 100 credit-risk skill queries (core credit risk, IFRS 9/Ind AS/CECL, PD/LGD/EAD & IRB, Basel III/IV/RWA/ICAAP, CCAR/DFAST/stress testing, MRM/SR 11-7/AI risk, wholesale/retail/cards/SME, scorecards/collections/EWS, CCR/XVA, SAS/Python/SQL/RCSA across India and key hubs), longest since last success first | LinkedIn public job search |
| 1b | Descriptions, applicant counts and apply links for the most promising unread roles found so far | LinkedIn job pages |
| 2 | 420 India GCC & MNC target employers, restricted with LinkedIn's exact company filter (`f_C`), batched up to 8 employers per request (with automatic overflow split when capped), longest-waiting first | LinkedIn public job search |
| 3 | One Naukri probe, and the roles from your LinkedIn and Naukri job alert emails when connected | Naukri.com, `inbox/alerts.json` |
| 4 | Public job feeds for 524 India-based GCC and MNC employers, searched for credit risk terms and filtered strictly to India. Portals that answer and take a search term are then asked for two more terms, which take turns so that all eight run every four scans | Workday, Oracle HCM, Eightfold, Phenom, Radancy, Avature, SuccessFactors, Greenhouse, Lever, SmartRecruiters, Ashby, Goldman Careers, Deutsche Bank Beesite, BofA Careers, Wells Fargo Careers, Amazon Jobs, Atlassian Careers, public listings |
| 5 | Matching and deduplication, descriptions of the remaining promising roles, then lookups of missing LinkedIn company ids | LinkedIn job pages |
| 6 | Scoring, tiering, top-10 digest, publication | — |

Each search looks back 30 hours, or further (up to 72) when it did not complete last time. Nothing is searched twice in one scan.

**Matching.** Listings merge on employer, normalised title and city. A new requisition id on the same portal, posted more than 72 hours from the earlier one, is a separate vacancy with its own adverts, date and marks.

Failed, capped, rate-limited or blocked sources are recorded as coverage gaps and shown on the Coverage tab. They are never reported as zero vacancies.

## Dashboard

- **Shortlist** — KPIs, a daily target ("Applied today: X of 5", counted in IST, with the best 5 unmarked roles scoring 75+, or fewer when fewer qualify), the top 10 to apply to, and every scored role with filters for posting window (30h, 72h, 7 days, all), tier, employer category, city, platform, **India only** (on by default), target employers and verified-fresh roles. **Second look** lists skipped roles that are still open, first seen in the last 14 days and scoring 75+, with **Reopen** and **I applied**. Each role opens a panel with its score breakdown, freshness evidence, matched keywords and source links. CSV export.
- **Skip reasons** — after a skip, one optional tap records why: too junior, too senior, wrong function, location, pay, already applied or other. "Already applied" saves the role as Applied without today's date. The Tracker tab shows totals for the last 30 days.
- **Tracker** — stage, follow-up date and notes for each role you save or apply to, with due follow-ups first. Also holds your profile (years and skills), which shows gaps and adjusts the ranking, and optional sync between devices. See [Tracker and sync](#tracker-and-sync).
- **Employers** — all 561 India-targeted GCC, MNC, and domestic BFSI/risk employers (524 with configured ATS feeds) by category and tier, with roles found in 30h and 72h, career-portal feed status, and one-click LinkedIn (past 24 hours), Naukri (posted today) and careers-page searches.
- **Search launcher** — the LinkedIn skill queries with last-scan results, Naukri advanced searches, and the weekly and monthly manual platforms (iimjobs, eFinancialCareers, Instahyre, Wellfound, Cutshort) with due reminders.
- **Coverage** — phase timings, per-query and per-portal outcomes, each LinkedIn search's last success (flagged after 48 hours without one), and run history.
- **Bulk tracking** — check individual rows or **Select all matching jobs**, then mark them **Applied**, **Skip**, **Saved**, or **Reset to New** together. Select all includes rows behind “Show more”, but never jobs outside the current filters. It does not submit job applications.
- **Logic** — the scoring formula, bands, keyword lists, exclusions and time-window rules, rendered from the same config the scanner used.

## Refreshing

| How | Steps |
| --- | --- |
| Automatic | Every four hours, triggered reliably by Google Apps Script via `inbox/scan_trigger.json`, with GitHub cron `17 1,5,9,13,17,21 * * *` (02:47, 06:47, 10:47, 14:47, 18:47 and 22:47 IST) as backup. No open browser is required. |
| Dashboard, no setup | Refresh → Open scan request → press Create on GitHub. The workflow runs only for issues opened by the repository owner with a title starting `[SCAN]`, and closes the issue with the top-10 when it finishes. |
| Dashboard, one click | Refresh → paste a fine-grained personal access token limited to this repository with **Actions: Read and write**. It is stored only in that browser. |
| GitHub | Actions → Credit risk job scan → Run workflow. |

A scan is one job of roughly 15 to 60 minutes. The dashboard shows "Scan running" and reloads itself when the run completes.

After each scheduled scan the workflow opens a GitHub issue with the top 10 and direct apply links, which GitHub emails to the repository owner. Set the repository variable `DIGEST_ISSUE` to `off` to stop it.

## Job alert emails

Naukri asks automated clients for an interactive check, so its search cannot be scanned. Its alert emails can. A small Google script in your own account reads only the alert senders (`jobalerts-noreply@linkedin.com`, `naukrialerts@naukri.com`, `jobalert@naukri.com`) with read-only Gmail access, and writes the job rows to `inbox/alerts.json`. That file is public: it holds job title, company, location, link, experience range and arrival time, never the email, your address or the sign-in codes in its links.

1. On Naukri, create job alerts for your searches (daily). On LinkedIn, turn on email for the alerts you want.
2. On GitHub, create a [fine-grained token](https://github.com/settings/personal-access-tokens/new) limited to this repository with **Contents: Read and write**.
3. Open [script.google.com](https://script.google.com), create a project, and replace `Code.gs` with [`tools/job_alerts/Code.gs`](tools/job_alerts/Code.gs).
4. Project Settings → tick "Show appsscript.json manifest file in editor", then replace that file with [`tools/job_alerts/appsscript.json`](tools/job_alerts/appsscript.json). This is what limits the script to read-only Gmail.
5. Project Settings → Script Properties → add `GITHUB_TOKEN` with the token from step 2.
6. In the editor choose `setup` and press Run, then approve. Google warns that the app is unverified, because it is your own script: Advanced → Go to project.

**Check:** the execution log ends with "Set up", and `inbox/alerts.json` appears here. After the next scan the Coverage tab shows the number of roles under "Job alert emails".
**If it fails:** "GitHub refused the token" means the token lacks Contents access to this repository. "Stopped" on the Coverage tab means no write for 36 hours: look at Executions in the script project, usually an expired token. "Not understood" counts cards whose layout the script did not recognise.
**If few arrive:** when fewer than 5 Naukri alert roles arrive in 7 days, the dashboard lists the alerts to create: credit risk modelling, model validation, model risk management, IFRS 9, ECL, credit policy and credit strategy. The scanner keeps its own 7-day count, because the inbox file holds about three days.

## Tracker and sync

Marks, stages, notes, skip reasons and your profile are stored in your browser. To share them between phone and laptop:

1. Create a **private** repository, for example `job-tracker`.
2. Create a fine-grained token limited to that repository with **Contents: Read and write**.
3. Dashboard → Tracker → Sync between devices: enter both. Repeat on the other device.

**Check:** the Tracker tab says "Synced", and `tracker.json` appears in the private repository.
The dashboard refuses a public repository. The token stays in that browser. When two devices change the same role, the later change is kept.

Skip and Applied follow a role through reposts and new links. A mark matched only by employer and title stops counting for roles first posted more than 30 days after it was made, and never covers a new requisition.

## GCC portal pilot (partial expansion)

### Reading LinkedIn company scan coverage

`queries` is the number planned. `attempted` excludes queries skipped for time or
throttling. `completed` counts searches with an `ok` outcome, including successful
empty results. `skipped_budget` is a coverage gap, not zero vacancies. `no company id`
counts employers LinkedIn has not been matched to yet: they are not searched by name,
because those searches used most of the request allowance for few results. Their roles
still come from the skill searches and career portals.

After the job searches and description reads, the scanner uses leftover LinkedIn time
to look up missing ids (at most 25 employers a scan). Results update the next scan's
cache. An offline dashboard rescore preserves the original request counters.

### Career-portal (ATS) coverage and throttling

`config/gcc_employers.json` is the active employer registry and now holds **561 strictly India-focused employers** (Global Capability Centres of foreign banks, insurers, consulting/Big 4 firms, analytics/risk-tech/enterprise MNC GCCs, credit bureaus, rating agencies, fintechs, asset managers, and Indian banks/NBFCs). **524 of them** have live-verified public ATS feeds configured directly:

- **Greenhouse** (130), **SuccessFactors RSS** (118), **Phenom SSR** (46), **Ashby** (40), **Workday CXS** (37), **Radancy** (37), **Eightfold** (34), **Lever** (26), **SmartRecruiters** (24), **Oracle HCM** (18), **Avature** (7), **Goldman Careers** (1), **Deutsche Bank Beesite** (1), **BofA Careers** (1), **Wells Fargo Careers** (1), **Amazon Jobs** (1), **Atlassian Careers** (1), **Voya India public table** (1).
- Gulf/Middle East banks and non-India-only entries have been removed from the active registry, scoring cities, and LinkedIn skill search locations so the system targets **India only**.
- Previously, only 5 pilot portals ran because `config/gcc_employers.json` had `"ats": null` for every row (overriding `config/employers.json`), and only 1 of 5 responded because 3 Workday sitemap sources hit Cloudflare `HTTP 429` challenges under unpaced parallel requests while Synchrony's featured-cards HTML changed.
- `run_ats()` now shares one vendor-paced `Http` client across workers (grouping all `*.myworkdayjobs.com` subdomains under one shared pacing lock and retry/cooldown policy), interleaves vendors round-robin, distinguishes Cloudflare challenges (`blocked`) from retryable rate limits (`throttled`), and uses a Workday circuit breaker so Workday challenges never block Greenhouse, Oracle, Lever, SmartRecruiters, or Ashby scans.

Run a quick ATS-only smoke test (without touching production state):

```sh
CRJS_DATA_DIR=/tmp/crjs-data CRJS_STATE_DIR=/tmp/crjs-state python -m scanner.pipeline --ats-only --max-queries 10
```

## Scoring formula

```
FINAL_SCORE = min(cap, role fit (0-35) + skills match (0-25) + employer tier (0-15)
                       + seniority (0-10) + location (0-5) + freshness (0-10))
```

| Band | Score |
| --- | --- |
| Tier 1 | 90-100 |
| Tier 2 | 75-89 |
| Tier 3 | 60-74 |
| Filtered out | below 60 |

- **Role fit** comes from the title: core credit-risk modeling titles 35, credit risk and risk analytics titles 30, adjacent analytical titles 20 (27 when the description names three or more core credit-risk terms).
- **Skills match** counts core terms (IFRS 9, ECL, PD, LGD, EAD, Basel, CCAR, CECL, IRB, stress testing, model validation and others), techniques and stack in the description.
- **Generic titles**: some employers post bare grades ("Manager", "Assistant Vice President"). When one comes back from an employer-restricted credit-risk search, its description is read and it is kept only if it names "credit risk" and at least four core terms.
- **Seniority** also sets a cap so grades land in the bands the master prompt assigns: only VP, AVP and Director titles can reach Tier 1; Senior Manager and Manager cap at Tier 2; Senior Analyst caps at Tier 3 outside tier-1 banks.
- **Freshness** is recalculated in the browser, so a score drifts down as a listing ages.
- **Exclusions**: interns and trainees; operational, market, fraud and other non-credit risk; software engineering and delivery roles without modeling; collections, recovery and underwriting operations; goodwill, asset and medical impairment; locations outside India; Analyst and Associate grades below the top-tier firms.

The master prompt's Section 3.4 formula was cut off after "FINA", so these weights are an implementation of the tier, exclusion, geography and freshness rules it does state. Everything is in [`config/scoring.json`](config/scoring.json); change it and push, and the dashboard re-scores stored roles without searching again.

## Freshness rules

- Primary window: last 30 hours. The dashboard opens on 72 hours when fewer than 10 roles cleared the threshold in 30.
- "Verified fresh" = inside 30 hours and found on two or more platforms, or a single-platform timestamp under 12 hours.
- A role seen only on an employer portal is flagged "Portal date · verify", because portal dates are often stale.
- LinkedIn's "1 day ago" covers 24 to 48 hours; a listing returned by the 30-hour filter is placed between 24 and 30 hours.
- A role known only from a job alert email shows when the alert arrived, and is never "verified fresh" on that alone.
- Roles are kept for 14 days after they were last seen.

## Repository layout

```
config/employers.json   95 employers: category, tier, aliases, LinkedIn query term, careers URL, job-feed adapter
config/search.json      LinkedIn queries, portal search terms, Naukri and manual-platform launch links, schedule
config/scoring.json     weights, bands, keyword lists, exclusions, time windows
scanner/                linkedin.py, ats.py, naukri.py, alerts.py, requirements.py, scoring.py, pipeline.py, digest.py
inbox/alerts.json       roles from job alert emails, written by the Google script
tools/job_alerts/       the Google script
site/                   static dashboard (index.html, app.js, styles.css) and published data
state/archive.json      roles seen in the last 14 days, used for deduplication and first-seen times
tests/                  offline tests; no test touches the network
.github/workflows/      scan.yml (search + publish), pages.yml (publish only, on code or config change)
```

## Changing things

- **Add or edit an employer**: edit `config/employers.json`. `aliases` decide which company names map to it; `query` is the term used in the LinkedIn company search; `ats` selects a job-feed adapter (`workday`, `oracle`, `greenhouse`, `lever`, `smartrecruiters`).
- **Change a query**: edit `config/search.json`. `ats.extra_terms` are the portal terms that take turns; Workday uses only its own three. Give a replaced LinkedIn search a new id, so it does not inherit the old one's last success.
- **Change weights, keywords or windows**: edit `config/scoring.json`.
- **Change the schedule**: edit the cron line in `.github/workflows/scan.yml` (UTC) and `schedule` in `config/search.json` (display only).

Run locally:

```bash
pip install -r requirements.txt
python -m unittest discover -s tests        # offline
python -m scanner.pipeline --rescore        # re-apply scoring, no network
python -m scanner.pipeline --max-queries 5  # small live smoke test
python -m scanner.pipeline                  # full scan
python -m http.server --directory site      # view the dashboard

# browser tests (Playwright), with the repository root served on port 8765
python -m http.server 8765 --bind 127.0.0.1 &
node tests/fixtures/tracker_sync.js
```

## Limits

- Sources are read logged-out with polite pacing. LinkedIn rate-limits shared runner addresses at times; the scanner backs off, then stops and reports the gap rather than retrying aggressively. No login, proxy or CAPTCHA bypass is used.
- LinkedIn's logged-out search matches keywords loosely, so skill searches return many unrelated listings; titles with no credit, risk or analytics signal are discarded before scoring.
- Career-portal feeds are configured for the employers whose public job feed answered the first scan. Others (for example Goldman Sachs, HSBC, UBS, the Indian private banks) are reached through LinkedIn and the careers links only.
- Naukri is covered through alert emails only when connected. iimjobs, eFinancialCareers, Instahyre, Wellfound and Cutshort are launch links, not automated sources.
- Scores are rule-based points; the optional profile adjusts the ranking, not the score. Years and skills are read from wording and can be wrong, and a listing may close after it is scanned.
- The repository and its job data are public, which GitHub Pages requires on the free plan. It holds no résumé, credentials, email content or application history.
