---
name: internship-alert-bot
description: Verify internship alert eligibility, diagnose missed emails and listing-source failures, and maintain this repository's watchlists and filters.
---

## Verify a company or listing

Run `verify.py` from the repository checkout using its virtual environment when available. The verifier reads the watchlists and seen-job state, fetches the selected sources, and uses the same alert checks as the monitors. It does not send email, save alert state, or dispatch Actions. Avoid using either monitor's main entry point for verification.

- Source check: `python verify.py --company 'Rivian'`. Repeat `--company` for multiple exact names. Check both CSVs for aliases and manual placeholders. Browser sources need Playwright and Chromium.
- Job check: `python verify.py --job '<official URL>'`. Add `--company '<watchlist name>'` if the URL or requisition ID does not identify one employer.
- Full audit: use `--all` only when the user requests all sources. Prefer existing Actions logs for a recent scheduled result. Reading logs uses no Actions minutes. Dispatch runs only on request.

## Interpret the evidence

- Report the check time, environment, commit, and any changed inputs when they affect the conclusion. A local result establishes behavior for that checkout. For a historical email or production incident, identify the relevant run and its commit before attributing it to a filter or fix.
- A completed fetch shows the connector returned normally. Call out partial pagination, cooldown deferrals, errors, skipped placeholders, and empty results. A missing match from a partial or failed fetch leaves coverage unverified. A seen record shows the bot recorded the job and cannot establish inbox delivery.
- For a matched job, report the stopping decision and the relevant evidence, such as the listed location or Workday URL location, an explicit graduate requirement, a seen-job key, or a missing application link. A timeout or access restriction leaves the link unverified and can still yield `would_alert`. Preserve confirmed US or Canadian options on multi-location postings.
- Verify board replacements through the employer's public careers site and the actual fetcher. Preserve identifiers for existing requisitions when possible. For code changes, run the relevant regression tests and report separately whether the change was pushed or exercised by a scheduled run.
