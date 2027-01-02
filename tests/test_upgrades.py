"""Unit tests for the coverage, precision, enrichment, alert, and sharding upgrades."""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scanner import adzuna, alerts, ats, common, linkedin, pipeline, scoring


class FakeResp:
    def __init__(self, text="", status_code=200, json_data=None):
        self.text = text
        self.status_code = status_code
        self._json = json_data

    def json(self):
        return self._json if self._json is not None else json.loads(self.text or "{}")


class FalseExclusionRescueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = common.load_json(common.CONFIG / "scoring.json")
        cls.emps = common.load_json(common.CONFIG / "gcc_employers.json")
        cls.scorer = scoring.Scorer(cls.cfg, cls.emps)

    def _score(self, title, company, location="Mumbai, India", description="", req=None):
        job = {"title": title, "company": company, "location": location, "description": description, "assume_india": True}
        if req:
            job["req"] = req
        return self.scorer.score(job, age_hours=8)

    def test_business_analyst_credit_roles_kept(self):
        r1 = self._score("Senior Business Analyst - Counterparty Credit Risk", "HSBC")
        self.assertIsNone(r1["excluded"], r1)
        r2 = self._score("FS-RISK CONSULTING-FSRM - CSTC-BASEL III BUSINESS ANALYST - MANAGER", "EY")
        self.assertIsNone(r2["excluded"], r2)
        # Generic risk business analyst without credit-risk/modeling focus stays excluded
        r3 = self._score("Risk Business Analyst", "Capco", description="Requirements gathering and Jira tickets.")
        self.assertEqual(r3["excluded"], "business_analyst")

    def test_senior_years_and_top_tier_banks_suppress_junior_grade(self):
        r1 = self._score("CECL / PPNR Model Analyst (2-12 Years Experience)", "Capgemini")
        self.assertIsNone(r1["excluded"], r1)
        r2 = self._score("Model Validation 2nd LOD Intermediate Analyst - C11", "Citi")
        self.assertIsNone(r2["excluded"], r2)
        r3 = self._score("Associate, AI Model Validation", "BlackRock")
        self.assertIsNone(r3["excluded"], r3)
        r4 = self._score("Analyst - Impairment Reporting", "Barclays")
        self.assertIsNone(r4["excluded"], r4)

    def test_irb_and_rwa_not_dropped_by_other_risk(self):
        r1 = self._score("Senior Risk & Compliance - IRB", "Capco")
        self.assertIsNone(r1["excluded"], r1)
        r2 = self._score("Market Risk RWA Senior Analyst", "Citi")
        self.assertIsNone(r2["excluded"], r2)

    def test_tier1_threshold_recalibrated_to_85(self):
        r = self._score("Vice President, Model Risk Management", "BNY", "Pune, India",
                        description="Credit risk, IFRS 9, ECL, PD, LGD, EAD, Basel, CCAR, stress testing, Python, SQL, SAS, logistic regression, backtesting.")
        self.assertEqual(r["band"], "Tier 1", r["score"])


class NewAtsAdapterTests(unittest.TestCase):
    def test_successfactors_malformed_xml_fallback(self):
        bad_xml = """<rss><channel><item>
        <title>Credit Risk & Model Validation Manager (Mumbai, India)</title>
        <link>https://careers.example/job/12345</link>
        <pubDate>Thu, 02 Jan 2027 06:00:00 +0000</pubDate>
        <description>Risk & capital work</description>
        </item></channel></rss>"""
        http = SimpleNamespace(get=lambda url, **kw: FakeResp(text=bad_xml))
        rows, st = ats.successfactors(http, {"name": "TestCo"}, {"host": "careers.example"}, ["credit risk"], {}, common.Budget(30))
        self.assertEqual(st, "ok")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["job_id"], "12345")

    def test_darwinbox_adapter(self):
        payload = {"message": {"jobs": [
            {"id": "db1", "title": "Credit Risk Manager", "location": "Bengaluru, India", "created_on": "2027-01-01"},
            {"id": "db2", "title": "Office Receptionist", "location": "Mumbai, India"},
        ]}}
        http = SimpleNamespace(get=lambda url, **kw: FakeResp(json_data=payload))
        rows, st = ats.darwinbox(http, {"name": "TestNBFC"}, {"host": "test.darwinbox.in"}, ["credit risk"], {"max_pages": 1}, common.Budget(30))
        self.assertEqual(st, "ok")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["platform"], "darwinbox")

    def test_workable_adapter(self):
        payload = {"results": [
            {"shortcode": "ABC1", "title": "Model Validation Lead", "location": {"city": "Pune", "countryCode": "IN"}, "published": "2027-01-01T10:00:00Z"},
        ]}
        http = SimpleNamespace(post=lambda url, **kw: FakeResp(json_data=payload))
        rows, st = ats.workable(http, {"name": "FinCo"}, {"account": "finco"}, ["credit risk"], {}, common.Budget(30))
        self.assertEqual(st, "ok")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["job_id"], "ABC1")

    def test_jsonld_detail_fetch(self):
        long_desc = "Credit risk modeling, IFRS 9, expected credit loss, Basel III, CCAR, stress testing, Python, SAS, SQL. " * 6
        html = f'<html><head><script type="application/ld+json">{json.dumps({"@type": "JobPosting", "description": long_desc, "datePosted": "2027-01-01"})}</script></head></html>'
        http = SimpleNamespace(get=lambda url, **kw: FakeResp(text=html))
        detail = ats.fetch_detail(http, "https://example.com/job/1", "radancy")
        self.assertIn("IFRS 9", detail["description"])
        self.assertEqual(detail["posted_date"], "2027-01-01")


class LinkedInAndAlertsUpgradeTests(unittest.TestCase):
    def test_linkedin_search_passes_fe_and_sort_and_marks_429(self):
        seen_params = []
        calls = {"n": 0}
        card_html = "".join(
            f'<div class="base-search-card" data-entity-urn="urn:li:jobPosting:{1000+i}"><a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/{1000+i}"></a><h3 class="base-search-card__title">VP Credit Risk {i}</h3><h4 class="base-search-card__subtitle">Citi</h4><span class="job-search-card__location">Mumbai, India</span><time datetime="2027-01-02">1 hour ago</time></div>'
            for i in range(10)
        )

        def fake_get(url, params=None, retries=0):
            calls["n"] += 1
            seen_params.append((dict(params), retries))
            if calls["n"] == 1:
                return FakeResp(text=card_html, status_code=200)
            raise common.Throttled("HTTP 429")

        http = SimpleNamespace(get=fake_get)
        cards, status = linkedin.search(http, '"credit risk"', "India", 86400, 2, common.Budget(30),
                                        experience_levels="4,5,6", sort_by="R")
        self.assertEqual(len(cards), 10)
        self.assertTrue(status["capped"])
        self.assertTrue(status["stopped_on_429"])
        self.assertEqual(seen_params[0][0]["f_E"], "4,5,6")
        self.assertEqual(seen_params[0][0]["sortBy"], "R")
        self.assertEqual(seen_params[0][1], 4)
        self.assertEqual(seen_params[1][1], 4)

    def test_alerts_accepts_all_8_platforms(self):
        now = common.now_utc()
        recent = common.iso(now - timedelta(hours=2))
        row_iim = {"platform": "iimjobs", "job_id": "1234567", "title": "VP Credit Risk", "company": "HSBC", "url": "https://www.iimjobs.com/j/vp-credit-risk-1234567", "received": recent}
        row_ind = {"platform": "indeed", "job_id": "abc123def456", "title": "Model Risk Lead", "company": "Citi", "url": "https://in.indeed.com/viewjob?jk=abc123def456", "received": recent}
        bad_url = {"platform": "iimjobs", "job_id": "7654321", "title": "VP Credit Risk", "company": "HSBC", "url": "https://evil.example/j/7654321", "received": recent}
        self.assertIsNotNone(alerts._row(row_iim, now, 72))
        self.assertIsNotNone(alerts._row(row_ind, now, 72))
        self.assertIsNone(alerts._row(bad_url, now, 72))

    def test_adzuna_unconfigured_clean(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            rows, st = adzuna.scan(SimpleNamespace(), ["credit risk"])
            self.assertEqual(rows, [])
            self.assertEqual(st["state"], "not_configured")


class ShardRoundTripTests(unittest.TestCase):
    def test_shard_merge_combines_observations_and_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            orig_data, orig_archive = pipeline.DATA, pipeline.ARCHIVE
            try:
                pipeline.DATA = tpath / "data"
                pipeline.ARCHIVE = tpath / "archive.json"
                now = common.iso(common.now_utc() - timedelta(hours=2))
                for name, jid, title in (("shard-a.json", "9001", "VP Credit Risk Modeling"), ("shard-b.json", "9002", "AVP Model Validation")):
                    common.save_json(tpath / name, {
                        "schema": 1, "shard": name, "started": now, "finished": now,
                        "observations": [{
                            "platform": "linkedin", "job_id": jid, "title": title, "company": "Barclays",
                            "location": "Pune, India", "url": f"https://www.linkedin.com/jobs/view/{jid}",
                            "seen_at": now, "estimate": [now, now, now, "hour"], "via": "S01",
                            "window": 30, "assume_india": True, "targeted": False,
                        }],
                        "queries": [{"id": jid, "kind": "skill", "label": title, "state": "ok", "returned": 1, "pages": 1, "capped": False}],
                        "ats_status": {}, "li_ok": {jid: now}, "learned": {}, "phases": [],
                        "li_stats": {"requests": 2, "throttle_events": 1, "aborted": False, "details": {"read": 1, "failed": 0, "unread": 0}, "ats_details": {"read": 0, "failed": 0, "unread": 0}},
                    })
                args = SimpleNamespace(init=False, rescore=False, max_queries=0, max_details=0, ats_only=False,
                                       linkedin_minutes=1, detail_minutes=1, ats_minutes=1, shard=None, shard_out=None, merge_shards=tpath)
                with mock.patch.object(pipeline.alerts, "read", return_value=([], {"state": "not_set_up", "returned": 0})):
                    scan = pipeline.Scan(args)
                    scan.run()
                jobs = common.load_json(pipeline.DATA / "jobs.json")["jobs"]
                status = common.load_json(pipeline.DATA / "status.json")
                self.assertGreaterEqual(len(jobs), 2)
                self.assertEqual(status["sources"]["linkedin"]["requests"], 4)
                self.assertEqual(status["sources"]["linkedin"]["throttle_events"], 2)
                self.assertEqual(status["sources"]["linkedin"]["queries"], 2)
            finally:
                pipeline.DATA, pipeline.ARCHIVE = orig_data, orig_archive


if __name__ == "__main__":
    unittest.main()
