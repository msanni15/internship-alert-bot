"""Check Workday listings from a home computer for the GitHub bot to use.

Workday answers most GitHub runs with HTTP 429, so this runs on a Mac and saves
what it finds. It never sends email or changes the seen-job state.
"""

import argparse
import concurrent.futures
from datetime import datetime, timezone

import monitor


# The Mac isn't using paid Actions minutes, and NVIDIA lists more internships
# than the bot's usual 60 seconds can page through.
SEARCH_TIME_BUDGET_SECONDS = 240


def check_company(row, seen_jobs):
    company = row["company"].strip()
    jobs = monitor.fetch_jobs_for_company(row)
    for job in jobs:
        # GitHub can't open Workday pages either, so the application link and
        # graduate requirement are checked here and stored with the job.
        result = monitor.evaluate_alert(job, seen_jobs, api_checks=True)
        if result["decision"] in monitor.SNAPSHOT_CHECK_DECISIONS:
            job["snapshot_check"] = {
                key: result[key]
                for key in ("decision", "application_link", "graduate_requirement")
            }
    return company, jobs


def build_snapshot(rows, seen_jobs, previous):
    companies = {}
    failures = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=9) as executor:
        futures = {executor.submit(check_company, row, seen_jobs): row["company"].strip() for row in rows}
        for future in concurrent.futures.as_completed(futures):
            company = futures[future]
            try:
                _, jobs = future.result()
            except Exception as error:
                failures.append(f"{company}: {error}")
                # Keep the last good result. Its own timestamp still expires it.
                if company in previous:
                    companies[company] = previous[company]
                continue
            companies[company] = {
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "jobs": jobs,
            }

    return companies, failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=monitor.WORKDAY_SNAPSHOT_FILE)
    args = parser.parse_args()
    monitor.SEARCH_TIME_BUDGET_SECONDS = SEARCH_TIME_BUDGET_SECONDS

    rows = [
        row for row in monitor.load_companies()
        if row["ats_type"].strip().lower() == "workday"
    ]
    previous = monitor.load_json_file(args.output, {}).get("companies", {})
    companies, failures = build_snapshot(rows, monitor.load_seen_jobs(), previous)
    monitor.save_json_file(args.output, {"companies": companies})

    for company, entry in sorted(companies.items()):
        print(f"{company}: {len(entry['jobs'])} jobs, checked {entry['fetched_at']}")
    for failure in failures:
        print(f"ERROR: {failure}")

    return 1 if len(failures) == len(rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
