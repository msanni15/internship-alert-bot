import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import monitor
import verify


class VerificationTests(unittest.TestCase):
    def test_dry_run_test_email_mode_never_sends(self):
        with (
            patch.object(monitor, "TEST_EMAIL_ONLY", True),
            patch.object(monitor, "DRY_RUN", True),
            patch.object(monitor, "send_email", side_effect=AssertionError("SMTP used")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            monitor.main()

    def test_exact_target_overrides_inherited_substring_filter(self):
        rows = [{"company": "Rivian"}, {"company": "Intel"}]
        with (
            patch.dict(os.environ, {"TARGET_COMPANIES": "Rivian"}),
            patch.object(monitor, "TEST_COMPANY", "intel"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(monitor.filter_companies_for_test(rows), rows[:1])

    def test_rivian_url_uses_requisition_id_and_reports_inconclusive_link(self):
        row = {"company": "Rivian", "ats_type": "custom/jibe", "ats_token": "https://careers.rivian.com"}
        job = monitor.make_job(
            "custom/jibe", "Rivian", row["ats_token"], "UIUC Research Park Intern - FPGA Design",
            "38593", "https://us-careers-rivian.icims.com/jobs/38593/login", location="Champaign, IL",
        )
        target = verify.identifiers("https://careers.rivian.com/careers-home/jobs/38593")
        with (
            patch.object(monitor, "fetch_jobs_for_company", return_value=[job]),
            patch.object(monitor, "application_link_status", return_value="unverified"),
        ):
            result = verify.verify_source("api", row, {}, target)
        match, = result["matches"]
        self.assertEqual(match["decision"], "would_alert")
        self.assertEqual(match["application_link"], "unverified")

    def test_intel_details_are_part_of_the_actual_decision(self):
        row = {"company": "Intel", "ats_type": "workday", "ats_token": "https://intel.wd1.myworkdayjobs.com/External"}
        path = "/job/US-California-Santa-Clara/SOC-Design-Verification-Intern_JR0287646"
        job = monitor.make_job(
            "workday", "Intel", row["ats_token"], "SOC Design Verification Intern",
            path, row["ats_token"]+path, location="Santa Clara, CA",
        )
        self.assertTrue(monitor.is_relevant_job(job)[0])
        with (
            patch.object(monitor, "fetch_jobs_for_company", return_value=[job]),
            patch.object(monitor, "get_workday_job_info", return_value={
                "jobDescription": "<li>Must be pursuing a Master's or PhD degree.</li>",
            }),
        ):
            result = verify.verify_source("api", row, {}, verify.identifiers("JR0287646"))
        self.assertEqual(result["matches"][0]["decision"], "graduate_only")

    def test_partial_nvidia_fetch_can_still_explain_a_foreign_location(self):
        row = {"company": "NVIDIA", "ats_type": "workday", "ats_token": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"}
        path = "/job/China-Shenzhen/AI-Developer-Technology-Engineering-Intern---2027_JR2024818"
        job = monitor.make_job(
            "workday", "NVIDIA", row["ats_token"], "AI Developer Technology Engineering Intern - 2027",
            path, row["ats_token"]+path, location="3 Locations", url_location="China Shenzhen",
        )
        def fetch(_row):
            print("NVIDIA: Workday rate limit reached; keeping collected jobs")
            return [job]
        with patch.object(monitor, "fetch_jobs_for_company", side_effect=fetch):
            result = verify.verify_source("api", row, {}, verify.identifiers(job["url"]))

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["matches"][0]["decision"], "foreign_location")

    def test_cli_ignores_mail_and_target_environment_flags(self):
        row = {"company": "Rivian", "ats_type": "custom/jibe", "ats_token": "https://careers.rivian.com"}
        output = io.StringIO()
        with (
            patch("sys.argv", ["verify.py", "--company", "Rivian"]),
            patch.dict(os.environ, {"TEST_EMAIL_ONLY": "true", "TEST_COMPANY": "NVIDIA"}),
            patch.object(verify, "load_watchlists", return_value=[("api", row)]),
            patch.object(monitor, "load_json_file", return_value={}),
            patch.object(monitor, "send_email", side_effect=AssertionError("SMTP used")),
            patch.object(monitor, "save_json_file", side_effect=AssertionError("State saved")),
            patch.object(monitor, "fetch_jobs_for_company", return_value=[]) as fetch,
            contextlib.redirect_stdout(output),
        ):
            verify.main()
        fetch.assert_called_once_with(row)
        self.assertEqual(json.loads(output.getvalue())["sources"][0]["status"], "empty")
