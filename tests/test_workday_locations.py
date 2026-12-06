import unittest
from unittest.mock import patch

import requests

import monitor


class WorkdayLocationTests(unittest.TestCase):
    def fetch_job(self, path, location, *, details=""):
        posting = {
            "title": "FPGA Design Intern",
            "externalPath": path,
            "locationsText": location,
            "postedOn": "Posted Today",
        }
        with (
            patch.object(monitor, "SEARCH_TERMS", ["intern"]),
            patch.object(monitor, "fetch_workday_page", return_value={"jobPostings": [posting]}),
            patch.object(
                monitor,
                "resolve_workday_locations",
                return_value=details,
            ) as resolve,
        ):
            if isinstance(details, Exception):
                resolve.side_effect = details
            job, = monitor.fetch_workday_jobs(
                "Example", "https://example.wd1.myworkdayjobs.com/External"
            )
        return job

    def test_foreign_url_location_when_detail_is_unavailable(self):
        cases = [
            ("/job/China-Shenzhen/FPGA-Intern_JR2024818", "3 Locations", "China Shenzhen"),
            ("/job/Vietnam-Hanoi/FPGA-Intern_JR2021301", "2 Locations", "Vietnam Hanoi"),
            ("/job/Armenia---Yerevan/FPGA-Intern_R5161-26", None, "Armenia Yerevan"),
        ]
        for path, location, expected in cases:
            with self.subTest(path=path):
                job = self.fetch_job(path, location, details=requests.Timeout())
                self.assertEqual(job["location"], expected)
                self.assertFalse(monitor.is_relevant_job(job)[0])

    def test_explicit_armenia_location_is_filtered(self):
        job = self.fetch_job("/job/FPGA-Intern", "Armenia - Yerevan")
        self.assertFalse(monitor.is_relevant_job(job)[0])

    def test_detail_locations_preserve_us_and_canada_options(self):
        path = "/job/China-Shenzhen/FPGA-Intern"
        for eligible_location in ("Santa Clara, CA", "Toronto, ON"):
            with self.subTest(location=eligible_location):
                locations = f"China - Shenzhen | {eligible_location}"
                job = self.fetch_job(path, "Multiple Locations", details=locations)
                self.assertEqual(job["location"], locations)
                self.assertTrue(monitor.is_relevant_job(job)[0])

    def test_job_title_slug_is_not_used_as_a_location(self):
        job = self.fetch_job("/job/China-Market-FPGA-Intern", None)
        self.assertEqual(job["location"], "")
        self.assertTrue(monitor.is_relevant_job(job)[0])

    def test_foreign_url_wins_over_unspecified_remote_location(self):
        job = self.fetch_job("/job/China-Shenzhen/FPGA-Intern", "Remote")
        self.assertFalse(monitor.is_relevant_job(job)[0])

    def test_unknown_location_without_foreign_evidence_is_eligible(self):
        job = self.fetch_job("/job/FPGA-Intern", "Multiple Locations", details=requests.Timeout())
        self.assertTrue(monitor.is_relevant_job(job)[0])

    def test_unknown_options_do_not_override_a_foreign_location(self):
        for location in ("China | Remote", "Yerevan; 2 Locations", "Hanoi / Remote"):
            with self.subTest(location=location):
                job = self.fetch_job("/job/FPGA-Intern", location)
                self.assertFalse(monitor.is_relevant_job(job)[0])


class ApplicationLinkTests(unittest.TestCase):
    def test_inconclusive_http_status_keeps_the_link(self):
        for status in (200, 401, 403, 429, 500, 503):
            with self.subTest(status=status), patch.object(requests, "get") as get:
                get.return_value.status_code = status
                self.assertTrue(monitor.is_url_healthy("https://example.com/job"))

    def test_confirmed_missing_http_status_excludes_the_link(self):
        for status in (404, 410):
            with self.subTest(status=status), patch.object(requests, "get") as get:
                get.return_value.status_code = status
                self.assertFalse(monitor.is_url_healthy("https://example.com/job"))

    def test_timeout_keeps_the_link(self):
        with patch.object(requests, "get", side_effect=requests.Timeout):
            self.assertTrue(monitor.is_url_healthy("https://example.com/job"))
