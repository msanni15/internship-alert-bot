"""Inspect the bot's sources and alert decisions without sending or saving alerts."""

import argparse
import contextlib
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import parse_qs, unquote, urlparse

import monitor


ROOT = Path(__file__).resolve().parent
WATCHLISTS = {"api": "companies.csv", "browser": "companies_browser.csv"}
SEEN_FILES = {"api": "seen_jobs.json", "browser": "seen_jobs_browser.json"}
PARTIAL_MESSAGES = ("stopping early", "keeping collected jobs")
REQUISITION = re.compile(
    r"(?:^|_)(jr\d+|r\d+(?:-\d+)*|\d{4,}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$",
    re.IGNORECASE,
)


def identifiers(value):
    value = str(value or "").strip()
    if not value:
        return set()
    parsed = urlparse(value)
    path = unquote(parsed.path).rstrip("/")
    ids = {path.casefold()} if path else set()
    ids.update(
        match[1].casefold() for segment in path.split("/")
        if (match := REQUISITION.search(segment))
    )
    ids.update(parse_qs(parsed.query).get("gh_jid", []))
    return ids


def matches_job(job, target):
    return bool(target & (identifiers(job.get("id")) | identifiers(job.get("url"))))


def load_watchlists():
    sources = []
    for kind, filename in WATCHLISTS.items():
        with (ROOT / filename).open(newline="", encoding="utf-8") as file:
            sources.extend((kind, row) for row in csv.DictReader(file))
    return sources


def source_matches_url(row, target_url):
    token = row["ats_token"].strip()
    if not token or not target_url.hostname:
        return False
    host = target_url.hostname.removeprefix("www.")
    parsed_token = urlparse(token)
    if parsed_token.hostname:
        return host == parsed_token.hostname.removeprefix("www.")
    board_hosts = {
        "greenhouse": {"boards.greenhouse.io", "job-boards.greenhouse.io"},
        "ashby": {"jobs.ashbyhq.com"},
        "lever": {"jobs.lever.co", "jobs.eu.lever.co"},
    }
    path = target_url.path.strip("/").split("/")
    return host in board_hosts.get(row["ats_type"], ()) and path[0].casefold() == token.casefold()


def read_git(*arguments):
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", *arguments],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def fetch_browser_jobs(row):
    import monitor_browser as browser_monitor
    from playwright.sync_api import sync_playwright

    if row["ats_type"] not in browser_monitor.FETCHERS:
        return None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(user_agent=browser_monitor.USER_AGENT)
            return browser_monitor.fetch_jobs_for_company(page, row)
        finally:
            browser.close()


def verify_source(kind, row, seen_jobs, target):
    company = row["company"]
    report = {"company": company, "workflow": kind, "source": row["ats_type"]}
    if not row["ats_token"].strip() or (kind == "api" and row["ats_type"] not in monitor.FETCHERS):
        return report | {"status": "skipped", "reason": "No automated fetcher configured"}

    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log):
            if kind == "api":
                jobs = monitor.fetch_jobs_for_company(row)
            else:
                jobs = fetch_browser_jobs(row)
    except monitor.RateLimitDeferred as error:
        return report | {"status": "deferred", "reason": str(error)}
    except Exception as error:
        lines = str(error).splitlines()
        return report | {"status": "failed", "reason": lines[0] if lines else type(error).__name__}

    if jobs is None:
        return report | {"status": "skipped", "reason": "No automated fetcher configured"}

    limits = [line for line in log.getvalue().splitlines() if any(marker in line for marker in PARTIAL_MESSAGES)]
    report.update(status="partial" if limits else "completed" if jobs else "empty", listings=len(jobs))
    if limits:
        report["reason"] = limits[-1]

    if target:
        matches = []
        for job in jobs:
            if not matches_job(job, target):
                continue
            location = job.get("location") or None
            url_location = job.get("url_location") or None
            try:
                decision = monitor.evaluate_alert(job, seen_jobs, api_checks=(kind == "api"))
            except Exception as error:
                lines = str(error).splitlines()
                decision = {"decision": "unverified", "reason": lines[0] if lines else type(error).__name__}
            matches.append({
                "title": job["title"],
                "url": job["url"],
                "location": location,
                "workday_url_location": url_location,
                "location_blocks_alert": monitor.has_blocked_international_location(
                    location, url_location=url_location or ""
                ),
                "updated_at": job.get("updated_at") or None,
                **decision,
            })
        report["matches"] = matches
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", action="append", default=[], help="Exact watchlist name. May be repeated.")
    parser.add_argument("--job", help="Official job URL or requisition ID. Add --company if the source is ambiguous.")
    parser.add_argument("--all", action="store_true", help="Check every configured source.")
    args = parser.parse_args()
    if args.all and (args.company or args.job):
        parser.error("--all must be used on its own")
    if not (args.all or args.company or args.job):
        parser.error("choose --company, --job, or --all")

    sources = load_watchlists()
    seen_by_workflow = {
        kind: monitor.load_json_file(ROOT / filename, {}) for kind, filename in SEEN_FILES.items()
    }
    target = identifiers(args.job)
    history = [
        {"workflow": kind, "seen_key": key, "company": job["company"], "url": job["url"]}
        for kind, seen in seen_by_workflow.items()
        for key, job in seen.items()
        if target and matches_job(job, target)
    ]

    if args.company:
        names = {name.strip().casefold() for name in args.company}
        missing = names - {row["company"].casefold() for _, row in sources}
        if missing:
            parser.error(f"unknown watchlist company: {', '.join(sorted(missing))}")
        sources = [(kind, row) for kind, row in sources if row["company"].casefold() in names]
    elif args.job:
        target_url = urlparse(args.job)
        names = {entry["company"].casefold() for entry in history}
        names.update(row["company"].casefold() for _, row in sources if source_matches_url(row, target_url))
        if len(names) != 1:
            parser.error("cannot identify a single employer for this job; provide --company")
        sources = [(kind, row) for kind, row in sources if row["company"].casefold() in names]

    if args.job:
        history = [entry for entry in history if entry["company"].casefold() in names]
    health = monitor.load_json_file(ROOT / "company_health.json", {})
    monitor.restore_rate_limit_cooldowns(health)
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": "local checkout",
        "commit": read_git("rev-parse", "HEAD"),
        "changed_inputs": read_git(
            "status", "--porcelain", "--", "verify.py", "monitor.py", "monitor_browser.py",
            *WATCHLISTS.values(), *SEEN_FILES.values(), "company_health.json",
        ),
        "sources": [verify_source(kind, row, seen_by_workflow[kind], target) for kind, row in sources],
    }
    if args.job:
        report.update(
            job=args.job,
            tracked=bool(sources),
            found_in_current_fetch=any(source.get("matches") for source in report["sources"]),
            seen_records=history,
            historical_delivery="unverified",
        )
        target_url = urlparse(args.job)
        if (target_url.hostname or "").endswith(".myworkdayjobs.com"):
            report["requested_url_location"] = monitor.workday_location_from_url(args.job) or None
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
