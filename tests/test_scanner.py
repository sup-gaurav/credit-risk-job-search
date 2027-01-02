"""Offline tests: no network. Run with `python -m unittest discover -s tests`."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="crjs-test-")
os.environ["CRJS_DATA_DIR"] = os.path.join(_tmp, "data")
os.environ["CRJS_STATE_DIR"] = os.path.join(_tmp, "state")

from scanner import alerts, ats, common, linkedin, naukri, pipeline, requirements  # noqa: E402
from scanner.scoring import Scorer  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
SCORING = common.load_json(common.CONFIG / "scoring.json")
LEGACY_EMPLOYERS = common.load_json(common.CONFIG / "employers.json")
ACTIVE_EMPLOYERS = common.load_json(common.CONFIG / "gcc_employers.json") or LEGACY_EMPLOYERS
SCORER = Scorer(SCORING, ACTIVE_EMPLOYERS)
T0 = datetime(2026, 11, 15, 7, 30, tzinfo=timezone.utc)

RICH = ("Develop IFRS 9 ECL credit risk models covering PD, LGD and EAD for retail and wholesale credit portfolios. Basel IRB model "
        "development and model validation, stress testing and scenario analysis for CCAR. Python, SAS, SQL, logistic "
        "regression, survival analysis, XGBoost, backtesting. " * 2)


def score(title, company, location="Mumbai, Maharashtra, India", age=5, **extra):
    return SCORER.score({"title": title, "company": company, "location": location, "assume_india": False, **extra}, age)


class TimeTests(unittest.TestCase):
    def test_relative_bounds(self):
        self.assertEqual(common.relative_bounds("3 hours ago"), (3.0, 4.0, "hour"))
        self.assertEqual(common.relative_bounds("Just now"), (0.0, 1.0, "hour"))
        self.assertEqual(common.relative_bounds("1 day ago"), (24.0, 48.0, "day"))
        self.assertEqual(common.relative_bounds("Posted Today"), (0.0, 24.0, "day"))
        self.assertEqual(common.relative_bounds("Posted Yesterday"), (24.0, 48.0, "day"))
        self.assertEqual(common.relative_bounds("Posted 30+ Days Ago")[2], "coarse")
        self.assertIsNone(common.relative_bounds("Actively hiring"))

    def test_window_tightens_day_precision(self):
        posted, earliest, latest, precision = common.posted_estimate(T0, common.relative_bounds("1 day ago"), 30)
        self.assertEqual(earliest, T0 - timedelta(hours=30))
        self.assertEqual(latest, T0 - timedelta(hours=24))
        self.assertEqual(posted, T0 - timedelta(hours=27))
        # a 72h query cannot tighten a "1 day ago" reading
        self.assertEqual(common.posted_estimate(T0, common.relative_bounds("1 day ago"), 72)[1], T0 - timedelta(hours=48))


class LinkedInTests(unittest.TestCase):
    def test_parse_cards(self):
        cards = linkedin.parse_cards((FIX / "linkedin_search.html").read_text())
        self.assertEqual([c["job_id"] for c in cards], ["4470000001", "4470000002"])
        first = cards[0]
        self.assertEqual(first["title"], "AVP - Credit Risk Modelling")
        self.assertEqual(first["company"], "Barclays")
        self.assertEqual(first["company_slug"], "barclays-bank")
        self.assertEqual(first["location"], "Noida, Uttar Pradesh, India")
        self.assertEqual(first["posted_text"], "3 hours ago")
        self.assertEqual(first["url"], "https://www.linkedin.com/jobs/view/4470000001")
        self.assertEqual(cards[1]["posted_text"], "1 day ago")

    def test_parse_detail(self):
        detail = linkedin.parse_detail((FIX / "linkedin_detail.html").read_text())
        self.assertIn("IFRS 9 ECL", detail["description"])
        self.assertEqual(detail["seniority_level"], "Mid-Senior level")
        self.assertEqual(detail["applicants_n"], 24)
        self.assertTrue(detail["reposted"])
        self.assertEqual(detail["apply_url"], "https://search.jobs.barclays/job/noida/avp/13015/1")

    def test_applicants(self):
        self.assertEqual(linkedin.parse_applicants("Over 200 applicants"), 201)
        self.assertEqual(linkedin.parse_applicants("37 applicants"), 37)

    def test_blocked_page_is_not_empty_result(self):
        self.assertTrue(linkedin.looks_blocked("<html><body class='authwall'>Sign in to LinkedIn</body></html>"))
        self.assertEqual(linkedin.parse_cards(""), [])

    def test_company_query_matches_master_prompt(self):
        kw = linkedin.company_keywords("Citi", ["credit risk", "IFRS 9"])
        self.assertEqual(kw, '"Citi" AND ("credit risk" OR "IFRS 9")')
        self.assertIn("f_TPR=r86400", linkedin.public_search_url(kw))

    def test_search_preserves_earlier_pages_on_mid_query_throttle(self):
        from types import SimpleNamespace
        # Build a full 10-card LinkedIn page so search() attempts page 2
        card_tpl = (FIX / "linkedin_search.html").read_text()
        from bs4 import BeautifulSoup
        base = BeautifulSoup(card_tpl, "html.parser").select_one("[data-entity-urn]")
        page1_parts = []
        for i in range(10):
            node = BeautifulSoup(str(base), "html.parser").select_one("[data-entity-urn]")
            node["data-entity-urn"] = f"urn:li:jobPosting:{4470000100 + i}"
            page1_parts.append(str(node))
        page1 = "\n".join(page1_parts)
        calls = []

        class FakeHttp:
            def get(self, url, **kw):
                calls.append(kw.get("retries"))
                if len(calls) == 1:
                    return SimpleNamespace(status_code=200, text=page1)
                raise common.Throttled("HTTP 429")

        cards, status = linkedin.search(FakeHttp(), "credit risk", "India", 86400, 3, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["pages"], 1)
        self.assertTrue(status["capped"])
        self.assertEqual(len(cards), 10)
        self.assertEqual(calls, [4, 4])

    def test_search_stops_early_on_partial_page(self):
        from types import SimpleNamespace
        page1 = (FIX / "linkedin_search.html").read_text()  # 2 cards (< 10)
        calls = []

        class FakeHttp:
            def get(self, url, **kw):
                calls.append(1)
                return SimpleNamespace(status_code=200, text=page1)

        cards, status = linkedin.search(FakeHttp(), "credit risk", "India", 86400, 5, common.Budget(60))
        self.assertEqual((status["state"], status["pages"], status["capped"], len(cards), len(calls)), ("ok", 1, False, 2, 1))

    def test_company_queries_are_batched_and_attributed(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            with patch.multiple(pipeline, DATA=Path(tmp) / "data", ARCHIVE=Path(tmp) / "state" / "archive.json"):
                scan = pipeline.Scan(SimpleNamespace(max_queries=0))
                emps = [
                    ("barclays", "Barclays", "1426"),
                    ("citi", "Citi", "11448"),
                    ("deutsche-bank", "Deutsche Bank", "1262"),
                    ("hsbc", "HSBC", "1241"),
                    ("ubs", "UBS", "1053"),
                    ("bny", "BNY", "1079"),
                    ("wells-fargo", "Wells Fargo", "1235"),
                    ("bank-of-america", "Bank of America", "1123"),
                    ("goldman-sachs", "Goldman Sachs", "1382"),
                    ("morgan-stanley", "Morgan Stanley", "497017"),
                ]
                queries = [
                    {"id": f"C{i+1:02d}", "kind": "company", "label": name, "employer_id": eid,
                     "keywords": '"credit risk"', "location": "India", "max_pages": 5,
                     "mode": "company_filter", "company_ids": [cid], "company_names": [name]}
                    for i, (eid, name, cid) in enumerate(emps)
                ]
                calls = []

                def fake_search(http, kw, loc, secs, max_pages, budget, company_ids=None, **kwargs):
                    calls.append(list(company_ids or []))
                    if "1426" in (company_ids or []):
                        return [
                            {"job_id": "1", "title": "VP Credit Risk", "company": "Barclays", "location": "Pune", "posted_text": "2 hours ago", "url": "https://linkedin.com/jobs/view/1"},
                            {"job_id": "2", "title": "AVP Credit Risk", "company": "Citi", "location": "Mumbai", "posted_text": "3 hours ago", "url": "https://linkedin.com/jobs/view/2"},
                        ], {"state": "ok", "pages": 1, "returned": 2, "capped": False}
                    return [], {"state": "ok", "pages": 1, "returned": 0, "capped": False}

                with patch.object(linkedin, "search", side_effect=fake_search):
                    done = scan.run_linkedin(queries, common.Budget(300))
                self.assertEqual(done, 10)
                self.assertEqual([len(c) for c in calls], [8, 2])
                by_id = {q["employer_id"]: q for q in scan.queries}
                self.assertEqual(len(scan.queries), 10)
                self.assertEqual((by_id["barclays"]["returned"], by_id["citi"]["returned"], by_id["ubs"]["returned"]), (1, 1, 0))
                self.assertTrue(all(q["state"] == "ok" and q["batched"] for q in scan.queries))
                self.assertEqual({o["via"] for o in scan.observations}, {"C01", "C02"})

    def test_capped_batch_splits_low_count_and_retries_straggler(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            with patch.multiple(pipeline, DATA=Path(tmp) / "data", ARCHIVE=Path(tmp) / "state" / "archive.json"):
                scan = pipeline.Scan(SimpleNamespace(max_queries=0))
                scan.guard = linkedin.ThrottleGuard(waits=(0,), cooloff=1, max_strikes=3)
                queries = [
                    {"id": "C01", "kind": "company", "label": "Barclays", "employer_id": "barclays",
                     "keywords": '"credit risk"', "location": "India", "max_pages": 5,
                     "mode": "company_filter", "company_ids": ["1426"], "company_names": ["Barclays"]},
                    {"id": "C02", "kind": "company", "label": "Citi", "employer_id": "citi",
                     "keywords": '"credit risk"', "location": "India", "max_pages": 5,
                     "mode": "company_filter", "company_ids": ["11448"], "company_names": ["Citi"]},
                ]

                def fake_search(http, kw, loc, secs, max_pages, budget, company_ids=None, **kwargs):
                    if len(company_ids or []) > 1:
                        return [
                            {"job_id": "10", "title": "VP Credit Risk", "company": "Barclays", "location": "Pune", "posted_text": "2 hours ago", "url": "https://linkedin.com/jobs/view/10"},
                        ], {"state": "ok", "pages": 5, "returned": 1, "capped": True}
                    if company_ids == ["11448"]:
                        return [
                            {"job_id": "20", "title": "AVP Model Risk", "company": "Citi", "location": "Mumbai", "posted_text": "1 hour ago", "url": "https://linkedin.com/jobs/view/20"},
                        ], {"state": "ok", "pages": 1, "returned": 1, "capped": False}
                    return [], {"state": "ok", "pages": 1, "returned": 0, "capped": False}

                with patch.object(linkedin, "search", side_effect=fake_search):
                    done = scan.run_linkedin(queries, common.Budget(300))
                self.assertEqual(done, 2)
                by_id = {q["employer_id"]: q for q in scan.queries}
                self.assertEqual((by_id["barclays"]["returned"], by_id["citi"]["returned"]), (1, 1))

                # Straggler retry on a skill query
                scan2 = pipeline.Scan(SimpleNamespace(max_queries=0))
                scan2.guard = linkedin.ThrottleGuard(waits=(0,), cooloff=1, max_strikes=3)
                attempts = []

                def flaky(http, kw, loc, secs, max_pages, budget, company_ids=None):
                    attempts.append(kw)
                    if len(attempts) <= 2:
                        raise common.Throttled("HTTP 429")
                    return [{"job_id": "99", "title": "Model Risk VP", "company": "Citi", "location": "Pune", "posted_text": "2 hours ago", "url": "https://linkedin.com/jobs/view/99"}], {"state": "ok", "pages": 1, "returned": 1, "capped": False}

                with patch.object(linkedin, "search", side_effect=flaky):
                    done2 = scan2.run_linkedin([{"id": "S13", "kind": "skill", "label": "MRM", "set": "Functional", "keywords": '"model risk"', "location": "India", "max_pages": 2}], common.Budget(300))
                self.assertEqual(done2, 1)
                self.assertEqual(len(scan2.queries), 1)
                self.assertEqual((scan2.queries[0]["state"], scan2.queries[0]["retried"], scan2.queries[0]["returned"]), ("ok", True, 1))

    def test_search_raises_on_page_zero_throttle(self):
        class FakeHttp:
            def get(self, url, **kw):
                raise common.Throttled("HTTP 429")

        with self.assertRaises(common.Throttled):
            linkedin.search(FakeHttp(), "credit risk", "India", 86400, 3, common.Budget(60))

    def test_http_retry_429_custom_base_cap_counts_throttle_events(self):
        from types import SimpleNamespace
        http = common.Http(min_gap=0.0, max_gap=0.0, retry_429=True, retry_429_base=2.0, retry_429_cap=12.0)
        seq = [
            SimpleNamespace(status_code=429, headers={}),
            SimpleNamespace(status_code=429, headers={}),
            SimpleNamespace(status_code=200, headers={}, text="ok"),
        ]
        waits = []
        with patch.object(http.session, "request", side_effect=seq), patch.object(common.time, "sleep", side_effect=waits.append):
            resp = http.get("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search", retries=4)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(http.throttle_events, 2)
        self.assertEqual(len(waits), 2)
        self.assertTrue(all(w <= 12.0 for w in waits))

    def test_throttle_guard_allows_two_cooloffs_before_abort(self):
        guard = linkedin.ThrottleGuard(waits=(0,), cooloff=1, max_strikes=3)
        budget = common.Budget(600)

        def fail():
            raise common.Throttled("HTTP 429")

        with patch.object(linkedin.time, "sleep") as slept:
            # First 3 strikes -> cooloff #1 (not aborted)
            for _ in range(3):
                self.assertIsNone(guard.run(fail, budget))
            self.assertEqual((guard.cooled, guard.aborted), (1, False))
            # A success resets strikes
            self.assertEqual(guard.run(lambda: "ok", budget), "ok")
            self.assertEqual(guard.strikes, 0)
            # Next 3 strikes -> cooloff #2 (not aborted)
            for _ in range(3):
                self.assertIsNone(guard.run(fail, budget))
            self.assertEqual((guard.cooled, guard.aborted), (2, False))
            # Next 3 strikes -> abort
            for _ in range(3):
                self.assertIsNone(guard.run(fail, budget))
            self.assertTrue(guard.aborted)
            self.assertEqual(slept.call_count, 2)


class ScoringTests(unittest.TestCase):
    def test_tier1_needs_core_title_senior_grade_and_evidence(self):
        job = score("AVP - Credit Risk Modelling", "Barclays", "Noida, Uttar Pradesh, India", description=RICH, applicants_n=10)
        self.assertGreaterEqual(job["score"]["total"], 90)
        self.assertEqual(job["band"], "Tier 1")
        self.assertEqual(job["employer_id"], "barclays")
        self.assertEqual(job["city"], "Delhi NCR")

    def test_senior_manager_caps_at_tier2(self):
        job = score("Senior Manager Credit Risk Analytics", "Genpact", description=RICH, applicants_n=10)
        self.assertEqual(job["band"], "Tier 2")
        self.assertLessEqual(job["score"]["total"], 89)

    def test_data_scientist_is_tier3_only_with_banking_context(self):
        self.assertEqual(score("Data Scientist", "Flipkart", "Bengaluru")["excluded"], "below_threshold")
        job = score("Data Scientist", "HDFC Bank", description=RICH)
        self.assertIsNone(job["excluded"])
        self.assertEqual(job["band"], "Tier 3")

    def test_exclusions(self):
        self.assertEqual(score("Operational Risk Manager", "HSBC", "Pune")["excluded"], "other_risk")
        self.assertEqual(score("Market Risk Quant VP", "Nomura")["excluded"], "other_risk")
        self.assertIsNone(score("Market and Credit Risk Quant, VP", "Morgan Stanley")["excluded"])
        self.assertEqual(score("Java Developer - Credit Risk Technology", "Citi", "Chennai")["excluded"], "engineering")
        self.assertEqual(score("Credit Risk Underwriting Manager", "Axis Bank")["excluded"], "operations")
        self.assertEqual(score("Credit Risk Intern", "Goldman Sachs")["excluded"], "junior")
        self.assertEqual(score("VP Credit Risk", "Citi", "London, United Kingdom")["excluded"], "non_india")
        self.assertEqual(score("Collections Executive", "Bajaj Finance Limited")["excluded"], "irrelevant")

    def test_policy_impairment_and_ai_risk_titles_qualify(self):
        for title in ("Head of Credit Policy", "Head - Credit Policy & Underwriting", "AVP Impairment", "AVP - Impairment & Provisioning",
                      "Credit Strategy Manager", "AI Risk Governance Lead", "Model Governance Lead", "Regulatory Capital Manager",
                      "Quantitative Risk Manager", "Financial Asset Impairment Manager"):
            self.assertIsNone(score(title, "Barclays")["excluded"], title)
        self.assertGreaterEqual(score("AVP Impairment", "Barclays")["score"]["total"], 75)

    def test_non_credit_titles_stay_filtered_out(self):
        for title in ("Data Engineer", "Senior Data Engineer", "Fraud Operations Manager", "Goodwill Impairment Manager",
                      "Hearing Impairment Specialist", "IT Impairment Developer", "Credit Underwriting Manager", "Data Governance Manager"):
            self.assertIsNotNone(score(title, "Barclays")["excluded"], title)

    def test_market_risk_model_roles_are_not_credit_roles(self):
        self.assertEqual(score("Model validation - Market Risk", "MUFG")["excluded"], "other_risk")
        self.assertEqual(score("Lead Model Validation_Pricing Models", "MUFG")["excluded"], "other_risk")
        self.assertIsNone(score("Vice President, Model Risk Management", "Barclays", description=RICH)["excluded"])
        self.assertEqual(score("Head of APAC Asset & Liability Management Risk", "JPMorganChase")["excluded"], "other_risk")

    def test_adjacent_title_needs_credit_context_once_read(self):
        plain = "Build dashboards for the sales team and track pipeline conversion across regions. " * 5
        self.assertEqual(score("Director, Sales Analytics", "Barclays", description=plain)["excluded"], "no_credit_context")
        self.assertIsNone(score("Director, Analytics", "Barclays", description=RICH)["excluded"])

    def test_senior_risk_analyst_is_not_junior(self):
        self.assertEqual(score("Senior Risk Analyst - Model Validation", "Deutsche Bank")["score"]["seniority_label"], "Senior Analyst / Consultant")

    def test_junior_grades_only_at_top_tier_firms(self):
        self.assertEqual(score("Credit Risk Analyst", "Some Finance Pvt Ltd")["excluded"], "junior_grade")
        top = score("Credit Risk Analyst", "Goldman Sachs", "Bengaluru", description=RICH)
        self.assertIsNone(top["excluded"])
        self.assertEqual(top["band"], "Tier 3")

    def test_employer_aliases(self):
        # These assertions describe the legacy registry; the GCC registry has different aliases and IDs.
        legacy = Scorer(SCORING, LEGACY_EMPLOYERS)
        cases = {"JPMorganChase": "jpmorgan-chase", "Citi": "citi", "Citigroup": "citi", "KPMG India": "kpmg", "EY": "ey",
                 "PwC Acceleration Centers in India": "pwc", "Bajaj Finance Limited": "bajaj-finserv", "SMFG India Credit": "fullerton-india",
                 "S&P Global": "s-p-global-market-intelligence", "Moody's": "moody-s-analytics", "Accenture in India": "accenture",
                 "TD Securities": "td-bank", "Kotak Mahindra Bank": "kotak-mahindra-bank"}
        for name, expected in cases.items():
            hit = legacy.match_employer(name)
            self.assertEqual(hit and hit["id"], expected, name)
        for name in ("Citizens Bank", "Jupiter Wagons", "Credila", "Bain Capital", "ICICI Lombard", "HDFC Life", "Bajaj Auto"):
            self.assertIsNone(legacy.match_employer(name), name)

    def test_freshness_points_decay(self):
        self.assertGreater(SCORER.freshness(5, 10), SCORER.freshness(40, 10))
        self.assertGreater(SCORER.freshness(40, 10), SCORER.freshness(200, 500))


class AtsTests(unittest.TestCase):
    class FakeResp:
        def __init__(self, payload, status=200):
            self.payload, self.status_code = payload, status

        def json(self):
            return self.payload

    def test_workday_filters_india_and_relevance(self):
        listing = {"total": 3, "jobPostings": [
            {"title": "AVP Credit Risk Model Validation", "externalPath": "/job/Mumbai/AVP_R1", "locationsText": "Mumbai", "postedOn": "Posted Today", "bulletFields": ["R1"]},
            {"title": "Credit Risk Lead", "externalPath": "/job/London/Lead_R2", "locationsText": "London", "postedOn": "Posted Today", "bulletFields": ["R2"]},
            {"title": "Receptionist", "externalPath": "/job/Pune/Rec_R3", "locationsText": "Pune", "postedOn": "Posted Today", "bulletFields": ["R3"]}]}
        detail = {"jobPostingInfo": {"jobDescription": "<p>IFRS 9 ECL</p>", "startDate": "2026-11-15", "location": "Mumbai, India"}}

        class FakeHttp:
            requests = 0

            def post(self, url, **kw):
                # tenant rejects the country facet -> adapter must retry without it and filter itself
                if kw["json"]["appliedFacets"]:
                    return AtsTests.FakeResp({}, 400)
                return AtsTests.FakeResp(listing)

            def get(self, url, **kw):
                return AtsTests.FakeResp(detail)

        emp = {"name": "Deutsche Bank", "ats": {"type": "workday", "host": "db.wd3.myworkdayjobs.com", "site": "DBWebsite"}}
        rows, status = ats.scan_employer(FakeHttp(), emp, ["credit risk"], {"max_pages": 1}, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual([r["title"] for r in rows], ["AVP Credit Risk Model Validation"])
        self.assertEqual(rows[0]["url"], "https://db.wd3.myworkdayjobs.com/DBWebsite/job/Mumbai/AVP_R1")
        self.assertIn("IFRS 9 ECL", rows[0]["description"])
        self.assertEqual(ats.posted_from_row(rows[0], T0)[3], "day")

    def test_failed_portal_is_a_gap_not_zero(self):
        class Boom:
            def post(self, *a, **k):
                raise ConnectionError("dns")
        emp = {"name": "X", "ats": {"type": "workday", "host": "x.wd1.myworkdayjobs.com", "site": "X"}}
        rows, status = ats.scan_employer(Boom(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual((rows, status["state"]), ([], "error"))

    def test_ashby_filters_india_and_relevance(self):
        payload = {"jobs": [
            {"id": "a1", "title": "Senior Credit Risk Analyst", "location": "Bengaluru, India", "secondaryLocations": [],
             "publishedAt": "2026-11-15T06:00:00Z", "jobUrl": "https://jobs.ashbyhq.com/oaknorth/a1",
             "applyUrl": "https://jobs.ashbyhq.com/oaknorth/a1/application", "descriptionPlain": "IFRS 9 PD LGD EAD modeling"},
            {"id": "a2", "title": "Credit Risk Director", "location": "New York, NY", "secondaryLocations": [],
             "publishedAt": "2026-11-15T06:00:00Z", "jobUrl": "https://jobs.ashbyhq.com/oaknorth/a2"},
            {"id": "a3", "title": "Office Manager", "location": "Gurugram, India", "secondaryLocations": [],
             "publishedAt": "2026-11-15T06:00:00Z", "jobUrl": "https://jobs.ashbyhq.com/oaknorth/a3"},
        ]}

        class FakeHttp:
            def get(self, url, **kw):
                return AtsTests.FakeResp(payload)

        emp = {"name": "OakNorth", "ats": {"type": "ashby", "board": "oaknorth"}}
        rows, status = ats.scan_employer(FakeHttp(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual([r["job_id"] for r in rows], ["a1"])
        self.assertEqual(rows[0]["platform"], "ashby")
        self.assertEqual(ats.posted_from_row(rows[0], T0)[3], "hour")

    def test_strict_india_regex_rejects_indiana_and_english_in(self):
        for loc in ("Indianapolis, IN", "Remote in United States", "Dubai, UAE", "Riyadh, Saudi Arabia", "London, UK"):
            self.assertIsNone(ats.INDIA.search(loc), loc)
        for loc in ("Bengaluru, Karnataka, India", "Mumbai", "Pune", "GIFT City", "Hyderabad", "Gurugram"):
            self.assertIsNotNone(ats.INDIA.search(loc), loc)

    def test_non_india_middle_east_excluded(self):
        for city in ("Dubai, United Arab Emirates", "Riyadh, Saudi Arabia", "Doha, Qatar", "Abu Dhabi, UAE"):
            job = score("VP Credit Risk Modeling", "Barclays", city, description=RICH)
            self.assertEqual(job["excluded"], "non_india", city)

    def test_http_vendor_pacing_and_429_handling(self):
        from types import SimpleNamespace
        http = common.Http(min_gap=0.0, max_gap=0.0, retry_429=True)
        self.assertEqual(http._pace_key("barclays.wd3.myworkdayjobs.com"), "myworkdayjobs.com")
        self.assertEqual(http._pace_key("citi.wd5.myworkdayjobs.com"), "myworkdayjobs.com")
        self.assertEqual(http._pace_key("boards-api.greenhouse.io"), "boards-api.greenhouse.io")

        # Cloudflare challenge fails immediately with challenge=True (never retried)
        calls = []

        def fake_challenge(method, url, **kw):
            calls.append(1)
            return SimpleNamespace(status_code=429, headers={"Cf-Mitigated": "challenge"})

        with patch.object(http.session, "request", side_effect=fake_challenge):
            with self.assertRaises(common.Throttled) as ctx:
                http.post("https://barclays.wd3.myworkdayjobs.com/wday/cxs/barclays/site/jobs")
        self.assertTrue(ctx.exception.challenge)
        self.assertEqual(len(calls), 1)

        # scan_employer maps Cloudflare challenge to state='blocked'
        emp = {"name": "Barclays", "ats": {"type": "workday", "host": "barclays.wd3.myworkdayjobs.com", "site": "s"}}
        class ChallHttp:
            def post(self, *a, **k):
                raise common.Throttled("HTTP 429 (Cloudflare challenge)", challenge=True)
        _, status = ats.scan_employer(ChallHttp(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual((status["state"], status["challenge"]), ("blocked", True))

        # Non-challenge 429 backs off and retries when retry_429=True
        seq = [SimpleNamespace(status_code=429, headers={"Retry-After": "1"}), SimpleNamespace(status_code=200, headers={})]
        with patch.object(http.session, "request", side_effect=seq), patch.object(common.time, "sleep") as slept:
            resp = http.get("https://boards-api.greenhouse.io/v1/boards/stripe/jobs")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(slept.called)

    def test_workday_circuit_breaker_preserves_other_vendors(self):
        from concurrent.futures import ThreadPoolExecutor as RealPool
        from types import SimpleNamespace
        from scanner import pipeline as pl
        with tempfile.TemporaryDirectory() as tmp:
            with patch.multiple(pl, DATA=Path(tmp) / "data", ARCHIVE=Path(tmp) / "state" / "archive.json"):
                scan = pl.Scan(SimpleNamespace(max_queries=0))
                scan.employers = {"categories": {}, "tiers": {}, "employers": [
                    {"n": i, "id": f"wd-{i}", "name": f"WD {i}", "aliases": [f"WD {i}"],
                     "ats": {"type": "workday", "host": f"w{i}.wd1.myworkdayjobs.com", "site": "s", "verified": True}}
                    for i in range(1, 6)
                ] + [
                    {"n": 99, "id": "gh-ok", "name": "GH OK", "aliases": ["GH OK"],
                     "ats": {"type": "greenhouse", "board": "ok", "verified": True}}
                ]}
                called = []

                def fake_scan(http, emp, terms, settings, budget):
                    called.append(emp["id"])
                    if emp["ats"]["type"] == "workday":
                        return [], {"state": "blocked", "error": "Cloudflare challenge", "challenge": True}
                    return [], {"state": "ok", "returned": 0}

                with patch.object(pl, "load_json", return_value=[]), patch.object(ats, "scan_employer", side_effect=fake_scan), \
                        patch.object(pl, "ThreadPoolExecutor", lambda max_workers=None: RealPool(max_workers=1)):
                    scan.run_ats(common.Budget(60))
                self.assertEqual(scan.ats_status["gh-ok"]["state"], "ok")
                states = [scan.ats_status[f"wd-{i}"]["state"] for i in range(1, 6)]
                self.assertEqual(states.count("blocked"), 3)
                self.assertEqual(states.count("skipped_throttled"), 2)

    def test_extra_portal_terms_take_turns_and_stop_when_a_vendor_fails(self):
        from types import SimpleNamespace
        kinds = {"or": "oracle", "sr": "smartrecruiters", "ph": "phenom", "wd": "workday", "gh": "greenhouse"}
        employers = [{"n": i, "id": f"{k}{i}", "name": f"{k}{i}", "aliases": [], "ats": {"type": t}}
                     for k, t in kinds.items() for i in range(20)]
        calls = []

        def fake_scan(http, emp, terms, settings, budget):
            extra = settings.get("only_terms")
            calls.append((emp["ats"]["type"], tuple(extra or ())))
            if emp["ats"]["type"] == "phenom" or (extra and emp["ats"]["type"] == "smartrecruiters"):
                return [], {"state": "error", "error": "offline"}
            row = {"company": emp["name"], "title": "Credit Policy Manager", "location": "Pune", "url": "https://x", "platform": emp["ats"]["type"]}
            return [{**row, "job_id": "usual"}] + ([{**row, "job_id": "new"}] if extra else []), {"state": "ok", "returned": 1}

        config = common.load_json(common.CONFIG / "search.json")["ats"]
        with patch.object(pipeline, "ARCHIVE", Path(_tmp) / "none.json"), patch.object(pipeline, "load_json", side_effect=lambda p, d=None: d if p.name in ("none.json", "gcc_listing_sources.json") else common.load_json(p, d)), \
                patch.object(ats, "scan_employer", side_effect=fake_scan):
            scan = pipeline.Scan(SimpleNamespace(max_queries=0))
            scan.employers = {"employers": employers}
            used = []
            for _ in range(4):
                calls.clear()
                detail = scan.run_ats(common.Budget(60))
                extra = [c for c in calls if c[1]]
                used += next(iter({c[1] for c in extra}))
                asked = {t: sum(c[0] == t for c in extra) for t in kinds.values()}
                self.assertEqual((asked["oracle"], asked["workday"], asked["greenhouse"], asked["phenom"]), (20, 0, 0, 0))
                self.assertLess(asked["smartrecruiters"], 20)  # three failures in a row end its extra requests
                self.assertEqual(detail["extra_listings"], 20)
        self.assertEqual(sorted(used), sorted(config["extra_terms"]))
        self.assertEqual(len(used), 8)
        self.assertEqual(scan.ats_status["sr0"]["state"], "ok")  # a failed extra search is not a gap in the usual one

    def test_extra_terms_reach_every_adapter_that_takes_one(self):
        class Recorder:
            def __init__(self):
                self.sent = []

            def get(self, url, **kwargs):
                self.sent.append(url + json.dumps(kwargs))
                return type("R", (), {"status_code": 200, "text": "<rss></rss>", "json": lambda self: {"data": {"positions": [], "roleSearch": {"items": []}}, "results": []}})()

            def post(self, url, **kwargs):
                return self.get(url, **kwargs)
        cfg = {"host": "h.example", "site": "s", "company": "c", "domain": "d", "account": "a", "path": "/p/search-results"}
        for name in ats.EXTRA_TERM_TYPES:
            http = Recorder()
            ats.ADAPTERS[name](http, {"name": "X"}, cfg, ["credit risk"], {"only_terms": ["impairment"]}, common.Budget(60))
            self.assertEqual(len(http.sent), 1, name)
            self.assertIn("impairment", http.sent[0], name)

    def test_active_registry_india_only_and_100_plus_ats(self):
        from collections import Counter
        ids = [e["id"] for e in ACTIVE_EMPLOYERS["employers"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([e["n"] for e in ACTIVE_EMPLOYERS["employers"]], list(range(1, len(ids) + 1)))
        ats_emps = [e for e in ACTIVE_EMPLOYERS["employers"] if e.get("ats")]
        self.assertGreaterEqual(len(ats_emps), 500)
        supported = set(ats.ADAPTERS) | {"public_listings"}
        ep_keys = []
        for e in ats_emps:
            a = e["ats"]
            t = a["type"]
            self.assertIn(t, supported, f"Unsupported ATS type {t} on {e['id']}")
            if t in ("greenhouse", "ashby"):
                ep_keys.append((t, a["board"].lower()))
            elif t in ("lever", "smartrecruiters"):
                ep_keys.append((t, a["company"].lower()))
            elif t in ("workday", "oracle", "phenom", "eightfold", "avature"):
                ep_keys.append((t, a["host"].lower(), (a.get("site") or a.get("path") or a.get("domain") or "").lower()))
            elif t in ("successfactors", "radancy", "beesite", "bofa", "wellsfargo", "amazon", "atlassian"):
                ep_keys.append((t, a["host"].lower()))
            else:
                ep_keys.append((t, a.get("url", "").lower()))
        dups = [k for k, c in Counter(ep_keys).items() if c > 1]
        self.assertEqual(dups, [], f"Duplicate ATS endpoints: {dups}")
        gulf = {"Dubai", "Riyadh", "Doha", "Abu Dhabi", "Jeddah", "Muscat", "Manama", "Kuwait City"}
        self.assertFalse(gulf & set(SCORING["location"]["primary"]["cities"]))
        self.assertFalse(gulf & set(SCORING["location"]["secondary"]["cities"]))
        search = common.load_json(common.CONFIG / "search.json")
        for q in search["linkedin"]["skill_queries"]:
            for loc in q.get("locations") or []:
                self.assertIn("India", loc)

    def test_eightfold_filters_india_and_relevance(self):
        payload = {"data": {"positions": [
            {"id": 101, "name": "VP Credit Risk Modeling", "locations": ["Mumbai, Maharashtra, India"],
             "postedTs": 1763186400, "positionUrl": "/careers/job/101"},
            {"id": 102, "name": "VP Credit Risk Modeling", "locations": ["London, UK"],
             "postedTs": 1763186400, "positionUrl": "/careers/job/102"},
            {"id": 103, "name": "Facilities Coordinator", "locations": ["Bengaluru, India"],
             "postedTs": 1763186400, "positionUrl": "/careers/job/103"},
        ]}}

        class FakeHttp:
            def get(self, url, **kw):
                return AtsTests.FakeResp(payload)

        emp = {"name": "Citi", "ats": {"type": "eightfold", "host": "citi.eightfold.ai", "domain": "citi.com"}}
        rows, status = ats.scan_employer(FakeHttp(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual([r["job_id"] for r in rows], ["101"])
        self.assertEqual(rows[0]["platform"], "eightfold")
        self.assertEqual(rows[0]["url"], "https://citi.eightfold.ai/careers/job/101")
        self.assertEqual(ats.posted_from_row(rows[0], T0)[3], "hour")

    def test_radancy_adapter(self):
        html_body = (
            '<ul>'
            '<li><a data-job-id="101" href="/en/job/gurugram/manager-risk-management/49841/101">'
            '<h2>Manager-Risk Management</h2><span class="job-location">Gurugram, India</span>'
            '<span class="job-date-posted">11/19/2026</span></a></li>'
            '<li><a data-job-id="102" href="/job/mumbai/wholesale-credit-risk-avp/13015/102">'
            'Wholesale Credit Risk - AVP<span class="job-location">Mumbai, India</span>'
            '<span class="job-date-posted">22 Dec</span></a></li>'
            '<li><a data-job-id="103" href="/job/bengaluru/risk-analyst/13015/103">View job</a></li>'
            '<li><a data-job-id="103" href="/job/bengaluru/risk-analyst/13015/103">'
            '<h2>Credit Risk Analyst</h2><span class="job-location">Bengaluru, India</span></a></li>'
            '<li><a data-job-id="104" href="/job/indy/credit-risk-vp/13015/104">'
            '<h2>VP Credit Risk</h2><span class="job-location">Indianapolis, IN</span></a></li>'
            '<li><a data-job-id="105" href="/job/mumbai/facilities/13015/105">'
            '<h2>Facilities Coordinator</h2><span class="job-location">Mumbai, India</span></a></li>'
            '</ul>'
        )
        class FakeResp:
            status_code = 200
            text = ""
            def json(self):
                return {"results": html_body}
        class FakeHttp:
            def get(self, *a, **k):
                return FakeResp()
        rows, state = ats.radancy(FakeHttp(), {"name": "Moody's"}, {"host": "careers.moodys.com"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(state, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["101", "102", "103"])
        self.assertEqual(rows[0]["posted_date"], "2026-11-19")
        self.assertEqual(rows[0]["platform"], "radancy")
        self.assertEqual(rows[1]["title"], "Wholesale Credit Risk - AVP")
        self.assertRegex(rows[1]["posted_date"], r"^\d{4}-12-22$")
        self.assertEqual(rows[2]["title"], "Credit Risk Analyst")

    def test_avature_adapter(self):
        global_html = (
            '<article class="article--result">'
            '<a href="https://bloomberg.avature.net/careers/JobDetail/Risk-Manager/46611">Risk Manager</a>'
            '<div class="article__header__text__subtitle">Mumbai, India</div>'
            '</article>'
            '<article class="article--result">'
            '<a href="https://bloomberg.avature.net/careers/JobDetail/Risk-Lead/46612">Risk Lead</a>'
            '<div class="article__header__text__subtitle">New York, USA</div>'
            '</article>'
            '<article class="article--result">'
            '<a href="https://bloomberg.avature.net/careers/JobDetail/Chef/46613">Executive Chef</a>'
            '<div class="article__header__text__subtitle">Bengaluru, India</div>'
            '</article>'
        )
        usi_html = (
            '<article class="article--result">'
            '<a href="https://usijobs.deloitte.com/en_US/careersUSI/JobDetail/Quality-Risk-AM/379134">'
            'Deloitte USI - Quality &amp; Risk Management - AM</a>'
            '<div class="article__header__text__subtitle">Hyderabad</div>'
            '</article>'
        )
        class FakeResp:
            def __init__(self, body):
                self.status_code = 200
                self.text = body
        class FakeHttp:
            def __init__(self, body):
                self.body = body
                self.urls = []
            def get(self, url, *a, **k):
                self.urls.append(url)
                return FakeResp(self.body)
        gh = FakeHttp(global_html)
        rows, state = ats.avature(gh, {"name": "Bloomberg"}, {"host": "bloomberg.avature.net", "path": "/careers/SearchJobs"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(state, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["46611"])
        self.assertEqual(rows[0]["location"], "Mumbai, India")
        self.assertTrue(all("India" in u for u in gh.urls))

        uh = FakeHttp(usi_html)
        urows, ustate = ats.avature(uh, {"name": "Deloitte"}, {"host": "usijobs.deloitte.com", "path": "/en_US/careersUSI/SearchJobs", "india_only": True}, ["risk"], {}, common.Budget(60))
        self.assertEqual(ustate, "ok")
        self.assertEqual([r["job_id"] for r in urows], ["379134"])
        self.assertEqual(urows[0]["platform"], "avature")
        self.assertTrue(all("India" not in u for u in uh.urls))

    def test_phenom_extracts_ddo_and_filters_india(self):
        ddo = {"eagerLoadRefineSearch": {"data": {"jobs": [
            {"jobId": "869094", "jobSeqNo": "FTG869094", "title": "\u200bInvestment Risk Analyst\u200b",
             "location": "Hyderabad, India", "country": "India", "postedDate": "2026-11-14T00:00:00.000+0000",
             "applyUrl": "https://example.com/apply?a=1&amp;b=2", "descriptionTeaser": "<b>Risk</b> analytics"},
            {"jobId": "999", "jobSeqNo": "FTG999", "title": "Credit Risk Director",
             "location": "New York, United States", "country": "United States", "postedDate": "2026-11-14T00:00:00.000+0000"},
            {"jobId": "888", "jobSeqNo": "FTG888", "title": "Office Receptionist",
             "location": "Mumbai, India", "country": "India", "postedDate": "2026-11-14T00:00:00.000+0000"},
        ]}}}
        html_doc = f"<html><script>phApp.ddo = {json.dumps(ddo)}; phApp.config = {{}};</script></html>"

        class TextResp:
            status_code = 200
            text = html_doc

        class FakeHttp:
            def get(self, url, **kw):
                return TextResp()

        emp = {"name": "Franklin Templeton", "ats": {"type": "phenom", "host": "careers.franklintempleton.com", "path": "/us/en/search-results"}}
        rows, status = ats.scan_employer(FakeHttp(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual([r["job_id"] for r in rows], ["869094"])
        self.assertEqual(rows[0]["title"], "Investment Risk Analyst")
        self.assertEqual(rows[0]["apply_url"], "https://example.com/apply?a=1&b=2")
        self.assertEqual(rows[0]["url"], "https://careers.franklintempleton.com/us/en/job/FTG869094")
        self.assertEqual(rows[0]["platform"], "phenom")
        self.assertEqual(ats.posted_from_row(rows[0], T0)[3], "day")

    def test_successfactors_rss_parses_dates_and_rejects_indiana(self):
        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item><title>No jobs currently available - Check out our other jobs</title><link>https://jobs.bunge.com/</link></item>
          <item><title>Team Lead - Credit Risk (PB, IN, 160059)</title>
            <link>https://jobs.bunge.com/job/Team-Lead-Credit-Risk/1390832433/?feedId=null&amp;utm_source=J2WRSS</link>
            <pubDate>Thu, 24 Dec 2026 02:00:00 GMT</pubDate>
            <description>&lt;p&gt;Manage credit risk limits&lt;/p&gt;</description></item>
          <item><title>Credit Risk Manager (Indianapolis, IN)</title>
            <link>https://jobs.bunge.com/job/Credit-Risk-Manager/1390839999/?feedId=null</link>
            <pubDate>Thu, 24 Dec 2026 02:00:00 GMT</pubDate></item>
          <item><title>Receptionist (Mumbai, MH, IN)</title>
            <link>https://jobs.bunge.com/job/Receptionist/1390838888/?feedId=null</link>
            <pubDate>Thu, 24 Dec 2026 02:00:00 GMT</pubDate></item>
        </channel></rss>"""

        class TextResp:
            status_code = 200
            text = rss

        class FakeHttp:
            def get(self, url, **kw):
                return TextResp()

        emp = {"name": "Bunge", "ats": {"type": "successfactors", "host": "jobs.bunge.com"}}
        rows, status = ats.scan_employer(FakeHttp(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual([r["job_id"] for r in rows], ["1390832433"])
        self.assertEqual(rows[0]["title"], "Team Lead - Credit Risk")
        self.assertEqual(rows[0]["url"], "https://jobs.bunge.com/job/Team-Lead-Credit-Risk/1390832433/")
        self.assertEqual(rows[0]["posted_iso"], "2026-12-24T02:00:00Z")
        self.assertEqual(rows[0]["platform"], "successfactors")

    def test_goldman_graphql_filters_india_and_parses_roles(self):
        payload = {"data": {"roleSearch": {"totalCount": 2, "items": [
            {"roleId": "191135_GS_MID_CAREER", "externalSource": {"sourceId": "191135"},
             "jobTitle": "Risk - Credit Risk - Vice President - Bengaluru", "division": "Risk Division",
             "locations": [{"city": "Bengaluru", "state": "Karnataka", "country": "India"}],
             "lastPostedDate": "2026-12-20T12:00:00Z", "shortDescription": "Credit risk modeling"},
            {"roleId": "200001_GS_MID_CAREER", "externalSource": {"sourceId": "200001"},
             "jobTitle": "Credit Risk VP", "division": "Risk Division",
             "locations": [{"city": "New York", "state": "NY", "country": "United States"}],
             "lastPostedDate": "2026-12-20T12:00:00Z"},
        ]}}}

        class FakeHttp:
            def post(self, url, **kw):
                return AtsTests.FakeResp(payload)

        emp = {"name": "Goldman Sachs", "ats": {"type": "goldman"}}
        rows, status = ats.scan_employer(FakeHttp(), emp, ["credit risk"], {}, common.Budget(60))
        self.assertEqual(status["state"], "ok")
        self.assertEqual([r["job_id"] for r in rows], ["191135"])
        self.assertEqual(rows[0]["url"], "https://higher.gs.com/roles/191135")
        self.assertEqual(rows[0]["posted_date"], "2026-12-20")
        self.assertEqual(rows[0]["platform"], "goldman")

    def test_linkedin_scan_false_excluded_from_phase1_but_included_in_ats(self):
        from types import SimpleNamespace
        scan = pipeline.Scan(SimpleNamespace(
            employer_start=0, employer_end=None, skill_start=0, skill_end=None, max_queries=0
        ))
        company_qs, _ = scan.linkedin_queries()
        q_ids = {q["employer_id"] for q in company_qs}
        self.assertEqual(len(company_qs), 595)
        self.assertIn("zurich-insurance", q_ids)
        self.assertIn("paypal", q_ids)
        self.assertIn("massmutual", q_ids)
        self.assertIn("6sense", q_ids)
        self.assertIn("cloudbees", q_ids)
        self.assertIn("cognition", q_ids)
        ats_ids = {e["id"] for e in scan.employers["employers"] if e.get("ats") and not e.get("same_as")}
        self.assertIn("zurich-insurance", ats_ids)
        self.assertIn("paypal", ats_ids)
        self.assertIn("massmutual", ats_ids)
        self.assertIn("cloudbees", ats_ids)
        self.assertIn("cognition", ats_ids)
        self.assertEqual(len(ats_ids), 523)

    def test_new_requested_adapters(self):
        class FakeResp:
            def __init__(self, body, status_code=200):
                self.status_code = status_code
                self.text = body if isinstance(body, str) else json.dumps(body)
                self._body = body
            def json(self):
                return self._body if not isinstance(self._body, str) else json.loads(self._body)

        class FakeHttp:
            def __init__(self, body):
                self.body = body
                self.urls = []
            def get(self, url, *a, **k):
                self.urls.append(url)
                return FakeResp(self.body)

        # eightfold v2 (HSBC)
        ef_v2 = {"positions": [
            {"id": 56377, "name": "AVP - Credit Analysis", "location": "Bangalore, Karnataka, India",
             "locations": ["Bangalore, Karnataka, India"], "t_create": 1796965310,
             "canonicalPositionUrl": "https://portal.careers.hsbc.com/careers/job/56377",
             "job_description": "<p>Credit risk modeling</p>"},
            {"id": 56378, "name": "AVP - Credit Analysis", "locations": ["London, UK"], "t_create": 1796965310},
        ]}
        h_ef = FakeHttp(ef_v2)
        rows, st = ats.eightfold(h_ef, {"name": "HSBC"}, {"host": "portal.careers.hsbc.com", "domain": "hsbc.com", "api_version": "v2"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["56377"])
        self.assertTrue(all("/api/apply/v2/jobs" in u for u in h_ef.urls))

        # avature FolderDetail (Bain)
        bain_html = (
            '<article class="article--result">'
            '<a href="https://careers.bain.com/jobs/FolderDetail/Risk-Lead-India/110462">Lead, Risk Analytics</a>'
            '<a href="https://careers.bain.com/jobs/FolderDetail/Risk-Lead-India/110462">Learn more</a>'
            '<div class="article__header__text__subtitle">Bengaluru, Mumbai</div>'
            '</article>'
        )
        rows, st = ats.avature(FakeHttp(bain_html), {"name": "Bain"}, {"host": "careers.bain.com", "path": "/jobs/SearchJobs"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([(r["job_id"], r["title"]) for r in rows], [("110462", "Lead, Risk Analytics")])

        # beesite (Deutsche Bank)
        db_body = {"SearchResult": {"SearchResultItems": [
            {"MatchedObjectDescriptor": {"PositionID": "77308", "PositionTitle": "Risk Senior Specialist, AVP",
             "PositionLocation": [{"CityName": "Mumbai", "CountryName": "Indien"}], "PublicationStartDate": "2026-12-29"}},
            {"MatchedObjectDescriptor": {"PositionID": "77309", "PositionTitle": "Facilities Manager",
             "PositionLocation": [{"CityName": "Mumbai", "CountryName": "Indien"}], "PublicationStartDate": "2026-12-29"}},
        ]}}
        rows, st = ats.beesite(FakeHttp(db_body), {"name": "Deutsche Bank"}, {"host": "api-deutschebank.beesite.de", "country_id": 81}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["77308"])
        self.assertEqual(rows[0]["posted_date"], "2026-12-29")

        # bofa (Bank of America)
        bofa_body = {"jobsList": [
            {"jobRequisitionId": "26037942", "postingTitle": "VP, Credit Risk Operations", "location": "Chennai, India",
             "postedDate": "10/15/2026", "jcrURL": "/en-us/job-detail/26037942/vp-credit"},
            {"jobRequisitionId": "999", "postingTitle": "VP, Credit Risk Operations", "location": "Charlotte, NC",
             "postedDate": "10/15/2026", "jcrURL": "/en-us/job-detail/999/vp-credit"},
        ]}
        rows, st = ats.bofa(FakeHttp(bofa_body), {"name": "Bank of America"}, {"host": "careers.bankofamerica.com"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["26037942"])
        self.assertEqual(rows[0]["posted_date"], "2026-10-15")

        # wellsfargo
        wf_html = (
            '<div class="card card-job"><h2 class="card-title"><a class="stretched-link" '
            'href="/en/jobs/r-574533/senior-lead-quantitative-analytics-specialist/">Senior Lead Quantitative Analytics Specialist</a></h2>'
            '<div data-id="r-574533"></div><ul><li>BENGALURU, Karnataka</li></ul></div>'
        )
        rows, st = ats.wellsfargo(FakeHttp(wf_html), {"name": "Wells Fargo"}, {"host": "www.wellsfargojobs.com"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["r-574533"])

        # amazon
        amz_body = {"jobs": [
            {"id_icims": "10638348", "title": "Senior Risk Manager", "country_code": "IND",
             "normalized_location": "Hyderabad, Telangana, IND", "posted_date": "December 29, 2026",
             "job_path": "/en/jobs/10638348/sr-risk-mgr", "description": "Risk role"},
            {"id_icims": "10638349", "title": "Senior Risk Manager", "country_code": "USA",
             "normalized_location": "Seattle, WA, USA", "posted_date": "December 29, 2026",
             "job_path": "/en/jobs/10638349/sr-risk-mgr"},
        ]}
        rows, st = ats.amazon(FakeHttp(amz_body), {"name": "Amazon"}, {"host": "www.amazon.jobs"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["10638348"])
        self.assertEqual(rows[0]["posted_date"], "2026-12-29")

        # atlassian
        at_payload = json.dumps([
            {"fields": {"id": "32555", "title": "Risk Analytics Lead", "locations": ["Remote - India - Remote"],
             "applyUrl": "https://careers-apac-atlassian.icims.com/jobs/32555/risk/job"}},
            {"fields": {"id": "32556", "title": "Risk Analytics Lead", "locations": ["Sydney, Australia"]}},
        ])
        at_html = f'<script>{{"data":{{"type":"json","value":{at_payload}}}}}</script>'
        rows, st = ats.atlassian(FakeHttp(at_html), {"name": "Atlassian"}, {"host": "www.atlassian.com"}, ["risk"], {}, common.Budget(60))
        self.assertEqual(st, "ok")
        self.assertEqual([r["job_id"] for r in rows], ["32555"])


class RequirementTests(unittest.TestCase):
    TERMS = requirements.compile_terms(SCORING)

    def test_years(self):
        cases = {"Minimum 10 years of relevant experience": (10, None), "Experience: 7 to 10 yrs": (7, 10), "Seven (7) years of experience": (7, None),
                 "12-15 years of post qualification experience": (12, 15), "should have 8 plus years of experience": (8, None),
                 "2 years of experience in SAS\nOverall 9+ years of work experience": (9, None),
                 "For more than 25 years the firm has grown. We create great experiences": (None, None),
                 "We have 15 years of experience in lending": (None, None), "Data covering 5 years of defaults": (None, None), "": (None, None)}
        for text, expected in cases.items():
            self.assertEqual(requirements.years(text), expected, text)

    def test_must_and_nice_to_have(self):
        found = requirements.extract("Responsibilities:\nBuild dashboards in Power BI\nRequirements:\nPython and SQL\nStrong understanding of Basel IRB\n"
                                     "FRM or CFA preferred\nGood to have:\nSAS\nBenefits\nFree lunch and Azure credits", self.TERMS)
        self.assertEqual(found["must"], ["Python", "SQL", "Basel", "IRB"])
        self.assertEqual(found["nice"], ["FRM", "CFA", "SAS"])


class NaukriTests(unittest.TestCase):
    def test_search_url(self):
        self.assertEqual(naukri.search_url("credit risk avp", "mumbai", 10, ["25to50"]),
                         "https://www.naukri.com/credit-risk-avp-jobs-in-mumbai?k=credit%20risk%20avp&l=mumbai&experience=10&ctcFilter=25to50&jobAge=1")

    def test_captcha_is_reported_not_bypassed(self):
        class Resp:
            status_code, text = 406, '{"message":"recaptcha required"}'

        class FakeHttp:
            def get(self, *a, **k):
                return Resp()
        rows, status = naukri.canary(FakeHttp())
        self.assertEqual((rows, status["state"]), ([], "interaction_required"))


class PipelineTests(unittest.TestCase):
    """End-to-end with every network call replaced."""

    def setUp(self):
        # Isolate writes even when another test module imported scanner before this module.
        from scanner import digest
        self.path_patch = patch.multiple(pipeline, DATA=Path(_tmp) / "data", ARCHIVE=Path(_tmp) / "state" / "archive.json")
        self.digest_patch = patch.object(digest, "DATA", Path(_tmp) / "data")
        alerts_patch = patch.object(alerts, "ALERTS", Path(_tmp) / "alerts.json")
        alerts_patch.start()
        self.addCleanup(alerts_patch.stop)
        self.addCleanup(lambda: (Path(_tmp) / "alerts.json").unlink(missing_ok=True))
        self.path_patch.start()
        self.digest_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.addCleanup(self.digest_patch.stop)
        self.orig = (linkedin.search, linkedin.fetch_detail, ats.scan_employer, naukri.canary, pipeline.now_utc, linkedin.resolve_company_ids)
        for name in ("data", "state"):
            folder = Path(_tmp) / name
            if folder.exists():
                for f in folder.iterdir():
                    f.unlink()

    def tearDown(self):
        (linkedin.search, linkedin.fetch_detail, ats.scan_employer, naukri.canary, pipeline.now_utc, linkedin.resolve_company_ids) = self.orig

    def run_scan(self, cards_by_query, ats_rows=None, argv=("--max-details", "20"), warm_cache=True):
        def fake_search(http, keywords, location, seconds, max_pages, budget, company_ids=None, **kwargs):
            haystack = keywords + " | " + " ".join(company_ids or [])
            matched, seen = [], set()
            for needle, cards in cards_by_query.items():
                if needle in haystack:
                    for c in cards:
                        if (c.get("_max_window", 0) <= 0 or seconds >= c["_max_window"] * 3600) and c["job_id"] not in seen:
                            matched.append(dict(c))
                            seen.add(c["job_id"])
            return matched, {"state": "ok", "pages": 1, "returned": len(matched), "capped": False}

        def fake_detail(http, job_id):
            return {"description": RICH, "applicants_text": "Be among the first 25 applicants", "applicants_n": 24, "apply_url": f"https://apply.example/{job_id}"}

        def fake_ats(http, emp, terms, settings, budget):
            if ats_rows and emp["id"] in ats_rows:
                return [dict(r) for r in ats_rows[emp["id"]]], {"state": "ok", "returned": len(ats_rows[emp["id"]])}
            return [], {"state": "error", "error": "offline"}

        linkedin.search, linkedin.fetch_detail, ats.scan_employer = fake_search, fake_detail, fake_ats
        # every employer resolves to a fake company id equal to its query term, except UBS (keyword fallback)
        linkedin.resolve_company_ids = lambda http, names, accept: [] if names[0] == "UBS" else [{"id": "id:" + names[0], "name": names[0]}]
        naukri.canary = lambda http: ([], {"state": "interaction_required"})
        sys.argv = ["pipeline", *argv]
        # Mocked portal scenarios need explicit portal targets, not the production source catalog.
        test_portals = {e["id"]: e["ats"] for e in LEGACY_EMPLOYERS["employers"]
                        if e["id"] in {"barclays", "deutsche-bank", "genpact"}}

        def fixture_load(path, default=None):
            if path == pipeline.ARCHIVE and warm_cache and not path.exists():
                return {"learned": {e["id"]: {"ids_rule": pipeline.IDS_RULE, "ids_at": common.iso(common.now_utc()),
                                     "linkedin_ids": [] if e["query"] == "UBS" else [{"id": "id:" + e["query"], "name": e["name"]}]}
                                    for e in ACTIVE_EMPLOYERS["employers"]}}
            if path.name == "gcc_listing_sources.json":
                return []
            if path.name == "gcc_employers.json":
                return {**ACTIVE_EMPLOYERS, "employers": [
                    {**e, "ats": test_portals.get(e["id"])} for e in ACTIVE_EMPLOYERS["employers"]
                ]}
            return common.load_json(path, default)

        with patch.object(pipeline, "load_json", side_effect=fixture_load):
            pipeline.main()
        data = Path(os.environ["CRJS_DATA_DIR"])
        return json.loads((data / "jobs.json").read_text())["jobs"], json.loads((data / "status.json").read_text())

    def card(self, job_id, title, company, location, posted, **extra):
        return {"job_id": job_id, "title": title, "company": company, "company_slug": company.lower().replace(" ", "-"), "location": location,
                "posted_text": posted, "posted_date": None, "badge": "", "url": f"https://www.linkedin.com/jobs/view/{job_id}", **extra}

    def test_dedup_across_queries_and_platforms(self):
        avp = self.card("1", "AVP - Credit Risk Modelling", "Barclays", "Noida, Uttar Pradesh, India", "3 hours ago")
        jobs, status = self.run_scan(
            {"id:Barclays": [avp], "model development": [avp], "id:JPMorgan": [self.card("2", "Vice President, Model Validation", "JPMorganChase", "Mumbai Metropolitan Region", "14 hours ago")]},
            ats_rows={"barclays": [{"company": "Barclays", "title": "AVP – Credit Risk Modelling", "location": "Noida", "url": "https://search.jobs.barclays/x", "job_id": "R9", "platform": "workday", "posted_text": "Posted Today"}]},
        )
        by_title = {j["title"]: j for j in jobs}
        self.assertEqual(len(jobs), 2)
        barclays = by_title["AVP - Credit Risk Modelling"]
        self.assertEqual(barclays["platforms"], ["linkedin", "workday"])
        self.assertEqual(barclays["posted_source"], "linkedin")  # LinkedIn is the source of truth for time
        self.assertEqual(barclays["precision"], "hour")
        self.assertGreaterEqual(len([v for s in barclays["sources"] for v in s["via"]]), 3)
        self.assertEqual(barclays["band"], "Tier 1")
        self.assertEqual(barclays["apply_url"], "https://apply.example/1")
        self.assertEqual(status["state"], "complete")
        self.assertEqual(status["sources"]["naukri"]["state"], "disabled")
        self.assertEqual(status["ats"]["barclays"]["state"], "ok")
        self.assertEqual(status["ats"]["deutsche-bank"]["state"], "error")
        self.assertEqual([p["id"] for p in status["phases"]], [1, "1b", 2, 3, 4, 5, 6])

    def test_a_missed_search_looks_further_back_next_time(self):
        _, status = self.run_scan({})
        self.assertEqual({q["window_hours"] for q in status["queries"]}, {72})  # never completed before: look back the full window
        archive = json.loads(pipeline.ARCHIVE.read_text())
        now = common.now_utc()
        archive["li_ok"].update({"S03": common.iso(now - timedelta(hours=5)), "S05": common.iso(now - timedelta(hours=40)),
                                 "S14": common.iso(now - timedelta(days=9))})
        common.save_json(pipeline.ARCHIVE, archive)
        _, status = self.run_scan({})
        window = {q["id"]: q["window_hours"] for q in status["queries"]}
        self.assertEqual((window["S03"], window["S05"], window["S14"]), (30, 44, 72))
        self.assertEqual(len(window), len(status["queries"]))  # every search runs once: no second pass over 72 hours

    def test_rescan_keeps_first_reading_and_first_seen(self):
        card = self.card("7", "Director, IFRS 9 ECL", "KPMG India", "Mumbai, Maharashtra, India", "5 hours ago")
        first, _ = self.run_scan({"id:KPMG": [card]})
        second, _ = self.run_scan({"id:KPMG": [dict(card, posted_text="5 hours ago")]})
        self.assertEqual(first[0]["first_seen"], second[0]["first_seen"])
        self.assertEqual(len(second), 1)

    def test_employer_without_a_company_id_is_a_gap_not_a_keyword_scan(self):
        _, status = self.run_scan({})
        modes = {q["label"]: q["mode"] for q in status["queries"] if q["kind"] == "company"}
        self.assertEqual(modes["Barclays"], "company_filter")
        self.assertNotIn("UBS", modes)
        barclays = next(q for q in status["queries"] if q["label"] == "Barclays")
        self.assertNotIn("Barclays", barclays["keywords"])  # the employer is constrained by id, not by keyword
        phase = next(p for p in status["phases"] if p["id"] == 2)
        self.assertEqual((phase["state"], phase["no_company_id"], phase["company_filter"]), ("partial", 1, phase["queries"]))
        self.assertEqual(status["sources"]["linkedin"]["no_company_id"], 1)

    def test_a_run_started_on_the_earlier_workflow_still_finishes(self):
        _, status = self.run_scan({}, argv=("--linkedin-shards-in", "linkedin-shards/*.json"))
        self.assertEqual(status["state"], "complete")
        self.assertTrue(status["queries"])

    def test_skill_searches_then_descriptions_then_companies(self):
        order, real_main = [], pipeline.main
        card = self.card("1", "AVP - Credit Risk Modelling", "Barclays", "Pune", "2 hours ago")

        def main():
            search, detail = linkedin.search, linkedin.fetch_detail

            def spy_search(*args, **kwargs):
                order.append("company" if args[6] else "skill")
                return search(*args, **kwargs)

            def spy_detail(*args):
                order.append("description")
                return detail(*args)
            linkedin.search, linkedin.fetch_detail = spy_search, spy_detail
            real_main()

        with patch.object(pipeline, "main", main):
            self.run_scan({"model development": [card]})
        self.assertEqual(list(dict.fromkeys(order)), ["skill", "description", "company"])

    def test_company_scans_start_with_the_longest_waiting_employer(self):
        self.run_scan({})
        archive = json.loads(pipeline.ARCHIVE.read_text())
        recent, old = common.iso(common.now_utc()), common.iso(common.now_utc() - timedelta(days=2))
        archive["li_ok"] = {k: old if k == "kpmg" else recent for k in archive["li_ok"]}
        common.save_json(pipeline.ARCHIVE, archive)
        _, status = self.run_scan({})
        self.assertEqual(next(q for q in status["queries"] if q["kind"] == "company")["employer_id"], "kpmg")

    def test_a_blocked_scan_puts_the_missed_searches_first_next_time(self):
        self.run_scan({})
        archive = json.loads(pipeline.ARCHIVE.read_text())
        archive["li_ok"] = {k: common.iso(common.now_utc() - timedelta(hours=4)) for k in archive["li_ok"]}
        common.save_json(pipeline.ARCHIVE, archive)
        ran, real_main = [], pipeline.main

        def main():
            search = linkedin.search

            def blocked_after_three(http, keywords, *args, **kwargs):
                if len(ran) >= 3:
                    raise linkedin.Throttled("HTTP 429")
                ran.append(keywords)
                return search(http, keywords, *args, **kwargs)
            linkedin.search = blocked_after_three
            real_main()

        with patch.object(pipeline, "main", main), patch.object(linkedin.time, "sleep"):
            _, blocked = self.run_scan({})
        skill = [q for q in blocked["queries"] if q["kind"] == "skill"]
        answered, missed = [q["id"] for q in skill if q["state"] == "ok"], [q["id"] for q in skill if q["state"] != "ok"]
        self.assertEqual((len(answered), len(missed)), (3, len(skill) - 3))
        self.assertTrue(blocked["sources"]["linkedin"]["aborted"])
        _, after = self.run_scan({})
        order = [q["id"] for q in after["queries"] if q["kind"] == "skill"]
        self.assertEqual(order, missed + answered)
        self.assertEqual(set(after["li_ok"]) & set(order), set(order))  # the Coverage tab gets each search's last success

    def test_planned_linkedin_requests_do_not_go_up(self):
        planned = []
        real = pipeline.Scan.run_linkedin

        def spy(scan, queries, budget):
            planned.append(sum(q["max_pages"] for q in queries))
            return real(scan, queries, budget)

        with patch.object(pipeline.Scan, "run_linkedin", spy):
            self.run_scan({})
            self.run_scan({})
        self.assertEqual(planned[0::2], [254, 254])  # 108 skill-search points planned pages (100 + 8 relevance companions)
        self.assertLessEqual(common.load_json(common.CONFIG / "search.json")["linkedin"]["max_pages_company"], 5)

    def test_cold_cache_searches_before_throttled_id_refresh(self):
        order = []
        real_prepare = pipeline.Scan.run_linkedin

        def search(scan, *args):
            order.append("search")
            return real_prepare(scan, *args)

        real_main = pipeline.main

        def main():
            def blocked(*args):
                order.append("lookup")
                raise linkedin.Throttled("HTTP 429")
            linkedin.resolve_company_ids = blocked
            real_main()

        with patch.object(pipeline.Scan, "run_linkedin", search), patch.object(pipeline, "main", main):
            _, status = self.run_scan({}, warm_cache=False)
        phase = status["phases"][0]
        self.assertEqual(order, ["search", "search", "lookup"])
        self.assertEqual(phase["attempted"], phase["queries"])
        self.assertEqual(phase["completed"], phase["queries"])
        company = next(p for p in status["phases"] if p["id"] == 2)
        self.assertEqual((company["state"], company["queries"], company["no_company_id"]), ("failed", 0, 595))
        self.assertEqual(status["sources"]["linkedin"]["id_refresh"], {"attempted": 1, "refreshed": 0, "stopped": "HTTP 429"})

    def test_failed_search_is_attempted_but_not_completed(self):
        real_main = pipeline.main

        def main():
            linkedin.search = lambda *args: ([], {"state": "http_503", "pages": 1, "returned": 0})
            real_main()

        with patch.object(pipeline, "main", main):
            _, status = self.run_scan({}, argv=("--max-queries", "2"))
        phase = next(p for p in status["phases"] if p["id"] == 2)
        self.assertEqual((phase["attempted"], phase["completed"], phase["outcomes"]), (2, 0, {"http_503": 2}))

    def test_empty_job_page_is_not_recorded_as_read(self):
        avp = self.card("61", "AVP - Credit Risk Modelling", "Barclays", "Pune", "3 hours ago")
        real_main = pipeline.main

        def main():
            linkedin.fetch_detail = lambda http, job_id: {}  # LinkedIn answered without a job page
            real_main()
        for attempt in range(1, 4):
            with patch.object(pipeline, "main", main):
                self.run_scan({"id:Barclays": [avp]})
            job = next(iter(json.loads(pipeline.ARCHIVE.read_text())["jobs"].values()))
            self.assertNotIn("detail_at", job)
            self.assertGreaterEqual(job["detail_tries"], min(attempt, 3))
        self.assertEqual(job["detail_tries"], 3)  # then it stops asking

    def test_requirements_survive_after_the_description_is_dropped(self):
        avp = self.card("62", "AVP - Credit Risk Modelling", "Barclays", "Pune", "3 hours ago")
        real_main = pipeline.main

        def main():
            linkedin.fetch_detail = lambda http, job_id: {"description": RICH + "\nRequirements\n8-12 years of experience in credit risk\nStrong knowledge of SAS\nTableau preferred"}
            real_main()
        with patch.object(pipeline, "main", main):
            jobs, _ = self.run_scan({"id:Barclays": [avp]})
        self.assertEqual((jobs[0]["req"]["years_min"], jobs[0]["req"]["years_max"]), (8, 12))
        self.assertIn("SAS", jobs[0]["req"]["must"])
        self.assertEqual(jobs[0]["req"]["nice"], ["Tableau"])

    def test_alert_roles_are_scored_and_naukri_is_covered(self):
        now = common.now_utc()
        row = {"title": "VP Credit Risk Modeling", "company": "Barclays", "location": "Mumbai", "received": common.iso(now - timedelta(hours=3))}
        common.save_json(alerts.ALERTS, {"updated": common.iso(now), "rows": [
            {**row, "platform": "naukri", "job_id": "251226000001", "url": "https://www.naukri.com/job-listings-vp-credit-risk-251226000001", "years": [10, 15]},
            {**row, "platform": "linkedin", "job_id": "4500000001", "title": "Director Model Validation"},
            {**row, "platform": "naukri", "job_id": "251226000002", "url": "https://evil.example/251226000002", "title": "AVP IFRS 9 Credit Risk"},
            {**row, "platform": "indeed", "job_id": "123456789"},
            {**row, "platform": "linkedin", "job_id": "4500000002", "received": common.iso(now - timedelta(days=9))},
        ]})
        jobs, status = self.run_scan({})
        by_title = {j["title"]: j for j in jobs}
        self.assertEqual(set(by_title), {"VP Credit Risk Modeling", "Director Model Validation", "AVP IFRS 9 Credit Risk"})
        vp = by_title["VP Credit Risk Modeling"]
        self.assertEqual((vp["platforms"], vp["precision"], vp["req"]["years_min"], vp["req"]["years_max"]), (["naukri"], "alert", 10, 15))
        self.assertEqual(vp["sources"][0]["via"], ["alert:naukri"])
        self.assertTrue(by_title["AVP IFRS 9 Credit Risk"]["sources"][0]["url"].startswith("https://www.naukri.com/"))
        self.assertFalse(by_title["Director Model Validation"]["score"]["title_only"])  # its description is read like any LinkedIn role
        self.assertEqual({k: status["sources"]["alerts"][k] for k in ("state", "linkedin", "naukri")}, {"state": "ok", "linkedin": 1, "naukri": 2})

    def test_a_search_date_replaces_the_alert_date_without_calling_it_a_repost(self):
        now = common.now_utc()
        common.save_json(alerts.ALERTS, {"updated": common.iso(now), "rows": [{
            "platform": "linkedin", "job_id": "77", "title": "x", "company": "y", "received": common.iso(now)}, {
            "platform": "linkedin", "job_id": "4500000077", "title": "AVP - Credit Risk Modelling", "company": "Barclays", "location": "Pune",
            "received": common.iso(now - timedelta(hours=30))}]})
        self.run_scan({}, argv=("--max-details", "0"))
        jobs, _ = self.run_scan({"id:Barclays": [self.card("4500000077", "AVP - Credit Risk Modelling", "Barclays", "Pune", "3 hours ago")]}, argv=("--max-details", "0"))
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0]["precision"], jobs[0]["posted_text"], jobs[0]["reposted"]), ("hour", "3 hours ago", False))

    def test_naukri_alerts_are_counted_over_a_week(self):
        start = common.now_utc()
        archive = {}

        def scan(days, *ids):
            now = start + timedelta(days=days)
            common.save_json(alerts.ALERTS, {"updated": common.iso(now), "rows": [
                {"platform": "naukri", "job_id": i, "title": "AVP", "company": "Bank", "received": common.iso(now - timedelta(hours=1))} for i in ids]})
            rows, status = alerts.read(now, 72)
            alerts.count_naukri(archive, rows, status, now)
            return status["naukri_7d"], status["naukri_since"]
        self.assertEqual(scan(0, "251200000001", "251200000002"), (2, common.iso(start)))
        self.assertEqual(scan(0.2, "251200000001"), (2, common.iso(start)))  # the same alert read twice is one role
        self.assertEqual(scan(5, "251200000003")[0], 3)  # the first two have left the inbox file, not the count
        self.assertEqual(scan(8)[0], 1)
        alerts.ALERTS.unlink()
        rows, status = alerts.read(start, 72)
        alerts.count_naukri(archive, rows, status, start)
        self.assertNotIn("naukri_7d", status)

    def test_silent_or_missing_alert_feed_is_a_gap(self):
        self.assertEqual(alerts.read(common.now_utc(), 72)[1]["state"], "not_set_up")
        common.save_json(alerts.ALERTS, {"updated": common.iso(common.now_utc() - timedelta(days=3)), "rows": []})
        self.assertEqual(alerts.read(common.now_utc(), 72)[1]["state"], "stale")
        alerts.ALERTS.write_text("{broken")
        self.assertEqual(alerts.read(common.now_utc(), 72)[1]["state"], "unreadable")

    def test_generic_grade_title_is_classified_from_description(self):
        generic = self.card("55", "3562971-Manager", "EXL", "Gurugram, Haryana, India", "4 hours ago")
        offtopic = self.card("56", "Receptionist", "EXL", "Gurugram, Haryana, India", "4 hours ago")
        jobs, _ = self.run_scan({"id:EXL": [generic, offtopic]})
        self.assertEqual([j["title"] for j in jobs], ["3562971-Manager"])
        self.assertEqual(jobs[0]["score"]["role"], 30)
        self.assertIn("Generic grade title", jobs[0]["score"]["role_class"])
        # the same bare title from an untargeted skill search is not kept
        jobs, _ = self.run_scan({"IFRS9": [self.card("57", "Manager", "Unknown Co", "Pune", "2 hours ago")]})
        self.assertFalse([j for j in jobs if j["title"] == "Manager"])

    def test_slow_search_phases_do_not_use_up_the_description_allowance(self):
        import time
        real_clock, real_main, clock = time.monotonic, pipeline.main, [0.0]

        def main():
            fake = linkedin.search

            def costly(*a, **k):  # every search costs 20 minutes of clock time, far beyond the description allowance
                clock[0] += 1200
                return fake(*a, **k)
            linkedin.search = costly
            return real_main()
        time.monotonic, pipeline.main = (lambda: clock[0]), main
        try:
            avp = self.card("71", "AVP - Credit Risk Modelling", "Barclays", "Noida, Uttar Pradesh, India", "3 hours ago")
            jobs, status = self.run_scan({"id:Barclays": [avp]}, argv=("--max-details", "20", "--linkedin-minutes", "1000000"))
        finally:
            time.monotonic, pipeline.main = real_clock, real_main
        self.assertEqual(status["sources"]["linkedin"]["details"]["read"], 1)
        self.assertGreater(jobs[0]["score"]["skills"], 0)

    def test_rescore_keeps_the_scan_record(self):
        avp = self.card("81", "AVP - Credit Risk Modelling", "Barclays", "Noida, Uttar Pradesh, India", "3 hours ago")
        _, before = self.run_scan({"id:Barclays": [avp]})
        self.assertGreater(before["funnel"]["observations"], 0)
        before["sources"]["linkedin"].update(requests=195, aborted=True)
        common.save_json(pipeline.DATA / "status.json", before)
        sys.argv = ["pipeline", "--rescore"]
        pipeline.main()
        after = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "status.json").read_text())
        self.assertEqual(after["funnel"]["observations"], before["funnel"]["observations"])
        self.assertEqual(after["sources"]["linkedin"], before["sources"]["linkedin"])
        self.assertEqual(len(after["queries"]), len(before["queries"]))

    def test_recent_title_only_role_is_read_on_the_next_scan(self):
        avp = self.card("91", "AVP - Credit Risk Modelling", "Barclays", "Noida, Uttar Pradesh, India", "3 hours ago")
        jobs, _ = self.run_scan({"id:Barclays": [avp]}, argv=("--max-details", "0"))
        self.assertTrue(jobs[0]["score"]["title_only"])
        jobs, status = self.run_scan({})  # the listing is not returned again, but it is still recent
        self.assertFalse(jobs[0]["score"]["title_only"])
        self.assertEqual(status["sources"]["linkedin"]["details"]["read"], 1)

    def test_ats_only_role_is_flagged(self):
        jobs, _ = self.run_scan({}, ats_rows={"genpact": [{"company": "Genpact", "title": "Vice President - Credit Risk Modeling", "location": "Gurugram",
                                                         "url": "https://genpact.example/1", "job_id": "G1", "platform": "workday", "posted_text": "Posted Today", "description": RICH}]})
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]["ats_only"])
        self.assertEqual(jobs[0]["precision"], "day")

    def test_newly_seen_old_or_undated_ats_jobs_are_not_fresh(self):
        rows = [{"company": "Genpact", "title": f"Vice President Credit Risk Modeling {i}",
                 "location": "Gurugram", "url": f"https://genpact.example/{i}", "job_id": f"OLD{i}",
                 "platform": "workday", "description": RICH, **stamp}
                for i, stamp in enumerate(({"posted_iso": "2020-01-01T00:00:00Z"}, {}))]
        _, status = self.run_scan({}, ats_rows={"genpact": rows})
        self.assertEqual(status["funnel"]["qualified_primary"], 0)
        self.assertEqual(status["funnel"]["qualified_secondary"], 0)
        digest = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "digest.json").read_text())
        self.assertEqual(digest["ids"], [])

    def test_multi_city_and_duplicate_url_dedup_with_alt_ids(self):
        now = common.now_utc()
        earlier = common.iso(now - timedelta(hours=10))
        later = common.iso(now - timedelta(hours=2))
        ey_id_1 = common.stable_id("ey", common.norm_title("Credit Risk Model Development Manager"), "Bengaluru")
        ey_id_2 = common.stable_id("ey", common.norm_title("Credit Risk Model Development Manager"), "Mumbai")
        pwc_id_1 = common.stable_id("pwc", common.norm_title("VP Credit Risk Advisory"), "Gurugram")
        pwc_id_2 = common.stable_id("pwc_ac", common.norm_title("VP Credit Risk Advisory"), "Kolkata")
        archive = {
            "jobs": {
                ey_id_1: {
                    "id": ey_id_1, "title": "Credit Risk Model Development Manager", "company": "EY",
                    "location": "Bengaluru, India", "first_seen": earlier, "last_seen": later, "assume_india": True,
                    "sources": {"linkedin:1001": {"platform": "linkedin", "job_id": "1001", "url": "https://www.linkedin.com/jobs/view/1001",
                                                  "posted_at": earlier, "precision": "hour", "via": ["S01"]}},
                },
                ey_id_2: {
                    "id": ey_id_2, "title": "Credit Risk Model Development Manager", "company": "EY",
                    "location": "Mumbai, India", "first_seen": later, "last_seen": later, "assume_india": True,
                    "sources": {"linkedin:1002": {"platform": "linkedin", "job_id": "1002", "url": "https://www.linkedin.com/jobs/view/1002",
                                                  "posted_at": later, "precision": "hour", "via": ["S01"]}},
                },
                pwc_id_1: {
                    "id": pwc_id_1, "title": "VP Credit Risk Advisory", "company": "PwC",
                    "location": "Gurugram, India", "first_seen": earlier, "last_seen": later, "assume_india": True,
                    "sources": {"linkedin:2001": {"platform": "linkedin", "job_id": "2001", "url": "https://www.linkedin.com/jobs/view/4469771107?trk=abc",
                                                  "posted_at": earlier, "precision": "hour", "via": ["S01"]}},
                },
                pwc_id_2: {
                    "id": pwc_id_2, "title": "VP Credit Risk Advisory (India)", "company": "PwC Acceleration Center India",
                    "location": "Kolkata, India", "first_seen": later, "last_seen": later, "assume_india": True,
                    "sources": {"linkedin:2002": {"platform": "linkedin", "job_id": "2002", "url": "https://www.linkedin.com/jobs/view/4469771107/?utm_source=x",
                                                  "posted_at": later, "precision": "hour", "via": ["S01"]}},
                },
            },
            "sources": {}, "learned": {}, "history": [],
        }
        common.save_json(pipeline.ARCHIVE, archive)
        args = type("Args", (), {"init": False, "rescore": False, "max_queries": 0, "max_details": 0,
                                 "no_secondary": True, "ats_only": False, "linkedin_minutes": 1, "detail_minutes": 1,
                                 "ats_minutes": 1, "employer_start": 0, "employer_end": None, "skill_start": 0,
                                 "skill_end": None, "linkedin_shard_out": None, "linkedin_shards_in": None})()
        scan = pipeline.Scan(args)
        scan.publish(finished=False)
        out = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "jobs.json").read_text())["jobs"]
        ey_jobs = [j for j in out if j["company"] == "EY"]
        self.assertEqual(len(ey_jobs), 1)
        self.assertEqual(set(ey_jobs[0]["cities"]), {"Bengaluru", "Mumbai"})
        self.assertIn(ey_id_2, ey_jobs[0]["alt_ids"])
        self.assertTrue(ey_jobs[0]["role_key"])
        pwc_jobs = [j for j in out if "PwC" in j["company"]]
        self.assertEqual(len(pwc_jobs), 1)
        self.assertIn(pwc_id_2, pwc_jobs[0]["alt_ids"])

    def test_generic_identical_description_dedup_keeps_distinct_roles(self):
        now = common.now_utc()
        ts = common.iso(now - timedelta(hours=4))
        desc_same = ("Lead Expert Credit VAR model risk management validation for global investment bank portfolios. "
                     "Develop credit risk stress testing frameworks using Python, SAS, SQL, Basel IRB, PD, LGD and EAD. " * 2)
        desc_diff = ("Lead Expert IFRS 9 ECL retail credit risk scorecard development and monitoring for APAC portfolios. "
                     "Strong experience with IFRS 9 impairment, vintage analysis, Python, SQL and logistic regression. " * 2)
        archive = {
            "jobs": {
                "sg1": {"id": "sg1", "title": "Lead Expert", "company": "Societe Generale", "location": "Bengaluru, India",
                        "generic_candidate": True, "first_seen": ts, "last_seen": ts, "assume_india": True,
                        "description": desc_same,
                        "sources": {"linkedin:3001": {"platform": "linkedin", "job_id": "3001", "url": "https://www.linkedin.com/jobs/view/3001", "posted_at": ts, "precision": "hour", "via": ["C01"]}}},
                "sg2": {"id": "sg2", "title": "Lead Expert", "company": "Societe Generale", "location": "Chennai, India",
                        "generic_candidate": True, "first_seen": ts, "last_seen": ts, "assume_india": True,
                        "description": desc_same,
                        "sources": {"linkedin:3002": {"platform": "linkedin", "job_id": "3002", "url": "https://www.linkedin.com/jobs/view/3002", "posted_at": ts, "precision": "hour", "via": ["C01"]}}},
                "sg3": {"id": "sg3", "title": "Lead Expert", "company": "Societe Generale", "location": "Bengaluru, India",
                        "generic_candidate": True, "first_seen": ts, "last_seen": ts, "assume_india": True,
                        "description": desc_diff,
                        "sources": {"linkedin:3003": {"platform": "linkedin", "job_id": "3003", "url": "https://www.linkedin.com/jobs/view/3003", "posted_at": ts, "precision": "hour", "via": ["C01"]}}},
            },
            "sources": {}, "learned": {}, "history": [],
        }
        common.save_json(pipeline.ARCHIVE, archive)
        args = type("Args", (), {"init": False, "rescore": False, "max_queries": 0, "max_details": 0,
                                 "no_secondary": True, "ats_only": False, "linkedin_minutes": 1, "detail_minutes": 1,
                                 "ats_minutes": 1, "employer_start": 0, "employer_end": None, "skill_start": 0,
                                 "skill_end": None, "linkedin_shard_out": None, "linkedin_shards_in": None})()
        scan = pipeline.Scan(args)
        scan.publish(finished=False)
        out = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "jobs.json").read_text())["jobs"]
        sg_jobs = [j for j in out if j["company"] == "Societe Generale" and j["title"] == "Lead Expert"]
        self.assertEqual(len(sg_jobs), 2)
        merged = next(j for j in sg_jobs if "sg2" in j["alt_ids"])
        self.assertEqual(set(merged["cities"]), {"Bengaluru", "Chennai"})

    def test_linkedin_repost_keeps_original_date_and_flags_reposted(self):
        now = common.now_utc()
        old_dt = common.iso(now - timedelta(days=6))
        new_dt = common.iso(now - timedelta(hours=3))
        archive = {
            "jobs": {
                "gs1": {"id": "gs1", "title": "Risk - Credit Risk - Vice President - Bengaluru", "company": "Goldman Sachs",
                        "location": "Bengaluru, India", "first_seen": old_dt, "last_seen": new_dt, "assume_india": True,
                        "sources": {
                            "linkedin:4001": {"platform": "linkedin", "job_id": "4001", "url": "https://www.linkedin.com/jobs/view/4001", "posted_at": old_dt, "precision": "hour", "via": ["C01"]},
                            "linkedin:4002": {"platform": "linkedin", "job_id": "4002", "url": "https://www.linkedin.com/jobs/view/4002", "posted_at": new_dt, "precision": "hour", "via": ["C01"]},
                        }},
            },
            "sources": {}, "learned": {}, "history": [],
        }
        common.save_json(pipeline.ARCHIVE, archive)
        args = type("Args", (), {"init": False, "rescore": False, "max_queries": 0, "max_details": 0,
                                 "no_secondary": True, "ats_only": False, "linkedin_minutes": 1, "detail_minutes": 1,
                                 "ats_minutes": 1, "employer_start": 0, "employer_end": None, "skill_start": 0,
                                 "skill_end": None, "linkedin_shard_out": None, "linkedin_shards_in": None})()
        scan = pipeline.Scan(args)
        scan.publish(finished=False)
        out = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "jobs.json").read_text())["jobs"]
        gs = next(j for j in out if j["id"] == "gs1")
        self.assertTrue(gs["reposted"])
        self.assertEqual(gs["posted_at"], old_dt)

    TITLE = "Risk - Credit Risk - Vice President - Bengaluru"

    def portal_row(self, job_id, days_ago, title=None):
        return {"company": "Genpact", "title": title or self.TITLE, "location": "Bengaluru, India", "url": f"https://genpact.example/{job_id}",
                "job_id": job_id, "platform": "workday", "posted_iso": common.iso(common.now_utc() - timedelta(days=days_ago)), "description": RICH}

    def test_new_requisition_with_an_old_title_is_a_new_vacancy(self):
        first, _ = self.run_scan({}, ats_rows={"genpact": [self.portal_row("R1", 21)]})
        advert = self.card("900", self.TITLE, "Genpact", "Bengaluru, India", "2 hours ago")
        # LinkedIn is read before the portal, so the advert first lands on the old record and must follow its requisition
        jobs, _ = self.run_scan({"id:Genpact": [advert]}, ats_rows={"genpact": [self.portal_row("R1", 21), self.portal_row("R2", 0.2)]})
        self.assertEqual(len(jobs), 2)
        old, new = sorted(jobs, key=lambda j: j["posted_at"])
        self.assertEqual(old["id"], first[0]["id"])
        self.assertEqual([s["url"] for s in old["sources"]], ["https://genpact.example/R1"])
        self.assertEqual({s["url"] for s in new["sources"]}, {"https://genpact.example/R2", "https://www.linkedin.com/jobs/view/900"})
        self.assertFalse(new["reposted"])
        self.assertNotEqual(old["role_key"], new["role_key"])  # a mark on one must not hide the other
        digest = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "digest.json").read_text())
        self.assertIn(new["id"], digest["ids"])
        again, _ = self.run_scan({"id:Genpact": [advert]}, ats_rows={"genpact": [self.portal_row("R1", 21), self.portal_row("R2", 0.2)]})
        self.assertEqual({j["id"] for j in again}, {j["id"] for j in jobs})

    def test_an_older_requisition_does_not_take_the_newer_ones_adverts(self):
        advert = self.card("901", self.TITLE, "Genpact", "Bengaluru, India", "2 hours ago")
        self.run_scan({"id:Genpact": [advert]}, ats_rows={"genpact": [self.portal_row("R2", 0.2)]})
        jobs, _ = self.run_scan({}, ats_rows={"genpact": [self.portal_row("R1", 21), self.portal_row("R2", 0.2)]})
        by_portal = {next(s["url"] for s in j["sources"] if s["platform"] == "workday"): j["platforms"] for j in jobs}
        self.assertEqual(by_portal, {"https://genpact.example/R1": ["workday"], "https://genpact.example/R2": ["linkedin", "workday"]})

    def test_same_round_requisitions_stay_one_role(self):
        rows = [self.portal_row(f"R{i}", 1 + i / 10) for i in range(4)]
        jobs, _ = self.run_scan({}, ats_rows={"genpact": rows})
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(jobs[0]["sources"]), 4)

    def test_archive_records_merged_by_earlier_versions_are_separated(self):
        now = common.now_utc()
        at = lambda days: common.iso(now - timedelta(days=days))  # noqa: E731
        def source(platform, job_id, days):
            return {"platform": platform, "job_id": job_id, "url": f"https://{platform}.example/{job_id}", "posted_at": at(days),
                    "first_seen": at(min(days, 2)), "last_seen": at(0), "precision": "day", "via": ["ats:goldman-sachs" if platform == "goldman" else "S03"]}
        merged = {"id": "gs1", "title": self.TITLE, "company": "Goldman Sachs", "location": "Bengaluru, India", "first_seen": at(9),
                  "last_seen": at(0), "assume_india": True, "reposted": True, "detail_at": at(8), "apply_url": "https://apply.example/new",
                  "sources": {f"{p}:{i}": source(p, i, d) for p, i, d in (("goldman", "189946", 24), ("linkedin", "4001", 9),
                                                                          ("goldman", "191135", 1), ("linkedin", "4002", 1))}}
        common.save_json(pipeline.ARCHIVE, {"jobs": {"gs1": merged}})
        for _ in range(2):  # the second pass must change nothing
            pipeline.Scan(type("Args", (), {"max_queries": 0})()).publish(finished=False)
            jobs = json.loads(pipeline.ARCHIVE.read_text())["jobs"]
            self.assertEqual(len(jobs), 2)
        new = next(j for k, j in jobs.items() if k != "gs1")
        self.assertEqual(set(jobs["gs1"]["sources"]), {"goldman:189946", "linkedin:4001"})
        self.assertEqual(set(new["sources"]), {"goldman:191135", "linkedin:4002"})
        self.assertEqual((new["vacancy"], new["reposted"], new.get("detail_at")), ("goldman:191135", False, None))
        self.assertNotIn("apply_url", jobs["gs1"])  # it could have led to either vacancy

    def test_ats_old_job_reposted_on_linkedin_is_flagged_reposted(self):
        now = common.now_utc()
        ats_dt = common.iso(now - timedelta(days=45))
        li_dt = common.iso(now - timedelta(hours=5))
        archive = {
            "jobs": {
                "jpm1": {"id": "jpm1", "title": "Credit Risk Management Governance Lead", "company": "JPMorgan Chase",
                         "location": "Mumbai, India", "first_seen": ats_dt, "last_seen": li_dt, "assume_india": True,
                         "sources": {
                             "oracle:210778204": {"platform": "oracle", "job_id": "210778204", "url": "https://jpmc.example/210778204", "posted_at": ats_dt, "precision": "day", "via": ["ats:jpmorgan"]},
                             "linkedin:4472497614": {"platform": "linkedin", "job_id": "4472497614", "url": "https://www.linkedin.com/jobs/view/4472497614", "posted_at": li_dt, "precision": "hour", "via": ["C01"]},
                         }},
            },
            "sources": {}, "learned": {}, "history": [],
        }
        common.save_json(pipeline.ARCHIVE, archive)
        args = type("Args", (), {"init": False, "rescore": False, "max_queries": 0, "max_details": 0,
                                 "no_secondary": True, "ats_only": False, "linkedin_minutes": 1, "detail_minutes": 1,
                                 "ats_minutes": 1, "employer_start": 0, "employer_end": None, "skill_start": 0,
                                 "skill_end": None, "linkedin_shard_out": None, "linkedin_shards_in": None})()
        scan = pipeline.Scan(args)
        scan.publish(finished=False)
        out = json.loads((Path(os.environ["CRJS_DATA_DIR"]) / "jobs.json").read_text())["jobs"]
        jpm = next(j for j in out if j["id"] == "jpm1")
        self.assertTrue(jpm["reposted"])
        self.assertEqual(jpm["original_posted_at"], ats_dt)


if __name__ == "__main__":
    unittest.main()
