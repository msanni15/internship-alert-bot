import unittest
from unittest.mock import MagicMock, patch

import monitor
import monitor_browser
from monitor_browser import PlaywrightTimeoutError


def linkedin_page(*ids):
    return "".join(
        f'<div class="base-search-card" data-entity-urn="urn:li:jobPosting:{i}">'
        f'<h3 class="base-search-card__title">Intern {i}</h3>'
        '<h4><a href="https://www.linkedin.com/company/linkedin">LinkedIn</a></h4>'
        '<span class="job-search-card__location">New York, NY</span></div>'
        for i in ids
    )


class GreenhouseLinkTests(unittest.TestCase):
    def evaluate(self, source, statuses):
        job = monitor.make_job(source, "Wing", "wing", "Aerodynamics Engineering Intern, Summer 2027", 8872473002,
                               "https://wing.com/careers/8872473002", "Palo Alto, California",
                               monitor.datetime.now(monitor.timezone.utc).isoformat())
        with patch.object(monitor, "application_link_status", side_effect=statuses):
            return job, monitor.evaluate_alert(job, {}, api_checks=True)["decision"]

    def test_uses_live_greenhouse_form_when_employer_page_is_missing(self):
        job, decision = self.evaluate("greenhouse", ["missing", "reachable"])
        self.assertEqual(decision, "would_alert")
        self.assertEqual(job["url"], "https://job-boards.greenhouse.io/embed/job_app?for=wing&token=8872473002")

    def test_removed_and_non_greenhouse_jobs_stay_held_back(self):
        self.assertEqual(self.evaluate("greenhouse", ["missing", "missing"])[1], "missing_application_link")
        self.assertEqual(self.evaluate("greenhouse", ["missing", "unverified"])[1], "missing_application_link")
        self.assertEqual(self.evaluate("lever", ["missing"])[1], "missing_application_link")


class LinkedInPaginationTests(unittest.TestCase):
    def test_overlapping_pages_keep_all_jobs(self):
        pages = [linkedin_page(1, 2), linkedin_page(2, 3), ""] + [""] * 5
        with patch.object(monitor, "get_html", side_effect=pages):
            jobs = monitor.fetch_linkedin_jobs("LinkedIn", "1337")
        self.assertEqual([job["id"] for job in jobs], ["1", "2", "3"])


class EightfoldTimeoutTests(unittest.TestCase):
    def fetch(self, listing):
        page = MagicMock()
        page.locator.return_value.is_visible.return_value = False
        page.query_selector.side_effect = lambda selector: listing if "/careers/job/" in selector else None
        page.query_selector_all.return_value = [listing] if listing else []
        with patch.object(monitor_browser, "goto_checked", side_effect=PlaywrightTimeoutError("Timeout")):
            return monitor_browser.fetch_eightfold_browser_jobs(page, "Micron", "https://careers.micron.com/careers")

    def test_rendered_listings_survive_an_idle_timeout(self):
        link = MagicMock()
        link.get_attribute.return_value = "/careers/job/1"
        link.inner_text.return_value = "Intern\nBoise, ID"
        self.assertEqual([job["title"] for job in self.fetch(link)], ["Intern"])

    def test_timeout_without_listings_still_fails(self):
        with self.assertRaises(PlaywrightTimeoutError):
            self.fetch(None)


if __name__ == "__main__":
    unittest.main()
