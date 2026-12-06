import unittest
from unittest.mock import patch

import monitor


class IntelEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.token = "https://intel.wd1.myworkdayjobs.com/External"
        self.row = {"company": "Intel", "ats_type": "workday", "ats_token": self.token}

    def job(self, requisition):
        path = f"/job/US-California-Santa-Clara/SOC-Design-Verification-Intern_{requisition}"
        return monitor.make_job(
            "workday", "Intel", self.token, "SOC Design Verification Intern",
            path, self.token + path, location="Santa Clara, CA",
        )

    def test_reported_graduate_only_role_is_excluded_without_a_lookup(self):
        self.assertFalse(monitor.is_relevant_job(self.job("JR0287640"))[0])

    def test_requirement_is_checked_before_alerting_other_intel_jobs(self):
        job = self.job("JR0287646")
        cases = [
            ("Must be pursuing a Master's or PhD degree.", False),
            ("Must be pursuing a bachelor's or master's degree.", True),
            ("Must have experience collaborating with PhD researchers.", True),
            ("A master's degree is preferred.", True),
        ]
        for requirement, should_alert in cases:
            with (
                self.subTest(requirement=requirement),
                patch.object(monitor, "DRY_RUN", True),
                patch.object(monitor, "fetch_one_company", return_value=(self.row, [job], None)),
                patch.object(monitor, "application_link_status", return_value="reachable"),
                patch.object(monitor, "get_workday_job_info", return_value={
                    "jobDescription": f"<li>{requirement}</li>",
                    "timeType": "Full time",
                }),
            ):
                new_jobs, _, _, _ = monitor.find_new_jobs([self.row], {})
                self.assertEqual(bool(new_jobs), should_alert)
