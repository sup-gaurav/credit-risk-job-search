"""Offline test of the Google script that turns job alert emails into rows, using made-up emails."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scanner import alerts, common  # noqa: E402


@unittest.skipUnless(shutil.which("node"), "Node.js runs the Google script outside Google")
class JobAlertScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = json.loads(subprocess.run(["node", str(ROOT / "tests/fixtures/job_alerts_harness.js")], check=True, capture_output=True, text=True).stdout)

    def test_reads_only_alert_senders(self):
        self.assertEqual(self.out["queries"][:2], ["{from:jobalerts-noreply@linkedin.com} newer_than:3d",
                                               "{from:naukrialerts@naukri.com from:jobalert@naukri.com} newer_than:3d"])
        manifest = json.loads((ROOT / "tools/job_alerts/appsscript.json").read_text())
        self.assertEqual([s for s in manifest["oauthScopes"] if "gmail" in s or "mail.google" in s], ["https://www.googleapis.com/auth/gmail.readonly"])

    def test_rows_are_clean_and_unknown_cards_are_counted(self):
        self.assertFalse(self.out["leaked"])  # no sign-in codes and nothing from the greeting
        rows = {r["job_id"]: r for r in self.out["saved"]["rows"]}
        self.assertEqual(set(rows), {"4400000001", "4400000002", "251200000001", "251200000002"})
        self.assertEqual(self.out["saved"]["unparsed"], 2)
        self.assertEqual((rows["4400000002"]["title"], rows["4400000002"]["company"]), ("Manager – Model Risk", "Bank B & Co"))
        first = rows["251200000001"]
        self.assertEqual((first["company"], first["title"], first["location"], first["years"]), ("Bank C", "AVP IFRS 9", "Hybrid - Mumbai, Pune", [8, 13]))
        self.assertEqual(rows["251200000002"]["url"], "https://www.naukri.com/job-listings-credit-risk-lead-251200000002")
        self.assertEqual(set(first), {"platform", "job_id", "title", "company", "location", "url", "years", "received"})

    def test_conflict_is_retried_and_unchanged_rows_are_not_rewritten(self):
        self.assertEqual(self.out["first"], 4)  # read, refused write, read, write
        self.assertEqual(self.out["second"], ["get"])

    def test_scanner_accepts_what_the_script_writes(self):
        target = Path(self.enterContext(tempfile.TemporaryDirectory())) / "alerts.json"
        common.save_json(target, self.out["saved"])
        with patch.object(alerts, "ALERTS", target):
            rows, status = alerts.read(common.now_utc(), 72)
        self.assertEqual((len(rows), status["state"], status["linkedin"], status["naukri"], status["unparsed"]), (4, "ok", 2, 2, 2))


if __name__ == "__main__":
    unittest.main()
