import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import monitor
import workday_snapshot

ROW = {"company": "Altera", "ats_type": "workday", "ats_token": "https://altera.wd1.myworkdayjobs.com/Altera", "priority": "High"}


def job(**extra):
    return monitor.make_job("workday", "Altera", ROW["ats_token"], "FPGA Engineering Intern, Summer 2027", "/job/1",
                            "https://altera.wd1.myworkdayjobs.com/Altera/job/1", "San Jose, California", "Posted Today", **extra)


class SnapshotTests(unittest.TestCase):
    def run_bot(self, jobs, age_hours=1, seen=None):
        fetched = datetime.now(timezone.utc) - timedelta(hours=age_hours)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "snapshot.json")
            path.write_text(json.dumps({"companies": {"Altera": {"fetched_at": fetched.isoformat(), "jobs": jobs}}}))
            with patch.object(monitor, "WORKDAY_SNAPSHOT_FILE", str(path)), \
                 patch.object(monitor, "DRY_RUN", False), \
                 patch.object(monitor, "fetch_one_company", side_effect=lambda row: (row, [], None)) as fetch, \
                 patch.object(monitor, "application_link_status", side_effect=AssertionError("Workday request")), \
                 patch.object(monitor, "get_workday_job_info", side_effect=AssertionError("Workday request")):
                result = monitor.find_new_jobs(
                    [dict(ROW)], {} if seen is None else seen, monitor.load_workday_snapshot())
                return result, fetch.call_count

    def test_fresh_snapshot_alerts_without_contacting_workday(self):
        seen = {}
        (new_jobs, errors, stats, _), fetches = self.run_bot([job(snapshot_check={"decision": "would_alert"})], seen=seen)
        self.assertEqual((len(new_jobs), errors, fetches, stats["companies_checked"]), (1, [], 0, 1))
        (again, _, _, _), _ = self.run_bot([job(snapshot_check={"decision": "would_alert"})], seen=seen)
        self.assertEqual(again, [])

    def test_mac_checks_are_respected(self):
        for check in ({"decision": "graduate_only", "graduate_requirement": "required"},
                      {"decision": "missing_application_link", "application_link": "missing"}):
            (new_jobs, _, _, _), _ = self.run_bot([job(snapshot_check=check)])
            self.assertEqual(new_jobs, [])

    def test_stale_snapshot_falls_back_to_direct_fetch(self):
        _, fetches = self.run_bot([job()], age_hours=13)
        self.assertEqual(fetches, 1)

    def test_missing_snapshot_is_ignored(self):
        with patch.object(monitor, "WORKDAY_SNAPSHOT_FILE", "/nonexistent/snapshot.json"):
            self.assertEqual(monitor.load_workday_snapshot(), {})

    def test_failed_company_keeps_previous_result_and_time(self):
        previous = {"Altera": {"fetched_at": "2026-12-26T00:00:00+00:00", "jobs": [job()]}}
        with patch.object(monitor, "fetch_jobs_for_company", side_effect=ValueError("down")):
            companies, failures = workday_snapshot.build_snapshot([ROW], {}, previous)
        self.assertEqual(companies, previous)
        self.assertEqual(failures, ["Altera: down"])


if __name__ == "__main__":
    unittest.main()
