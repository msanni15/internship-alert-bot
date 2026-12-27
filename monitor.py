import concurrent.futures
import csv
import json
import os
import re
import smtplib
import threading
import time
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup


COMPANIES_FILE = "companies.csv"
SEEN_JOBS_FILE = "seen_jobs.json"
DAILY_STATE_FILE = "daily_state.json"
COMPANY_HEALTH_FILE = "company_health.json"
# Written by workday_snapshot.py on a home computer. Workday rejects most GitHub runs.
WORKDAY_SNAPSHOT_FILE = "workday_snapshot.json"
WORKDAY_SNAPSHOT_MAX_AGE = timedelta(hours=12)
SNAPSHOT_CHECK_DECISIONS = {"graduate_only", "missing_application_link", "would_alert"}

TIMEZONE = "America/Los_Angeles"
DAILY_SUMMARY_HOUR = 23
RECENT_JOB_WINDOW_DAYS = 90
MIN_UPDATED_DATE = datetime.now(timezone.utc) - timedelta(days=RECENT_JOB_WINDOW_DAYS)
CONSECUTIVE_BAD_DAYS_THRESHOLD = 2

REQUEST_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0",
}

INTERN_KEYWORDS = [
    "intern",
    "interns",
    "internship",
    "internships",
    "winternship",
    "winternships",
    "summer",
    "fall",
    "winter",
    "co-op",
    "co op",
    "coop",
    "student",
    "students",
    "university",
    "early career",
]

ROLE_KEYWORDS = [
    "software",
    "software engineer",
    "software engineering",
    "engineering",
    "portfolio",
    "quant",
    "quantitative",
    "trading",
    "trader",
    "research",
    "machine learning",
    "ml",
    "ai",
    "computer vision",
    "fpga",
    "fpgas",
    "field-programmable gate array",
    "field programmable gate array",
    "rtl",
    "register-transfer level",
    "register transfer level",
    "hdl",
    "vhdl",
    "verilog",
    "systemverilog",
    "digital logic",
    "logic design",
    "logic verification",
    "digital design",
    "digital verification",
    "design verification",
    "formal verification",
    "functional verification",
    "silicon validation",
    "silicon verification",
    "soc",
    "uvm",
    "dft",
    "logic synthesis",
    "asic",
    "embedded",
    "firmware",
    "hardware",
    "systems",
    "c++",
    "java",
    "python",
    "cuda",
    "gpu",
    "robotics",
    "perception",
    "backend",
    "frontend",
    "full stack",
    "infrastructure",
    "platform",
    "security",
    "data",
]

BLOCKED_TITLE_KEYWORDS = [
    "phd",
    "ph.d",
    "master's",
    "masters",
    "mba",
    "new grad",
    "new college grad",
    # Point-in-time, not a permanent rule: as of Aug 2026, Fall 2026
    # postings are too-late-to-apply. Update to "fall 2027" once Fall 2026
    # listings stop appearing and Fall 2027 becomes the "too late" one -
    # don't leave this blocking a future fall's postings by mistake.
    "fall 2026",
]

BLOCKED_INTERNATIONAL_LOCATION_KEYWORDS = [
    "london",
    "united kingdom",
    "u.k.",
    "uk",
    "europe",
    "emea",
    "singapore",
    "hong kong",
    "india",
    "bangalore",
    "bengaluru",
    "hyderabad",
    "mumbai",
    "delhi",
    "australia",
    "sydney",
    "melbourne",
    "germany",
    "berlin",
    "munich",
    "armenia",
    "yerevan",
    "erevan",
    "france",
    "paris",
    "grenoble",
    "sophia antipolis",
    "sophia-antipolis",
    "toulouse",
    "villeurbanne",
    "montbonnot",
    "lyon",
    "rennes",
    "netherlands",
    "amsterdam",
    "ireland",
    "dublin",
    "saint albans",
    "eindhoven",
    "vienna",
    "dubai",
    "riyadh",
    "shenzhen",
    "switzerland",
    "zurich",
    "poland",
    "warsaw",
    "spain",
    "madrid",
    "barcelona",
    "japan",
    "tokyo",
    "china",
    "shanghai",
    "beijing",
    "chengdu",
    "guangzhou",
    "hangzhou",
    "nanjing",
    "suzhou",
    "wuhan",
    "taiwan",
    "taipei",
    "israel",
    "tel aviv",
    "petah-tikva",
    "brazil",
    "sao paulo",
    "mexico",
    "guadalajara",
    "argentina",
    "cordoba",
    "chile",
    "peru",
    "colombia",
    "bogota",
    "costa rica",
    "italy",
    "milan",
    "rome",
    "serbia",
    "belgrade",
    "malaysia",
    "penang",
    "kuala lumpur",
    "vietnam",
    "hanoi",
    "ho chi minh",
    "da nang",
    "philippines",
    "manila",
    "thailand",
    "bangkok",
    "indonesia",
    "jakarta",
    "south korea",
    "korea",
    "seoul",
    "sweden",
    "stockholm",
    "finland",
    "helsinki",
    "norway",
    "oslo",
    "denmark",
    "copenhagen",
    "belgium",
    "brussels",
    "portugal",
    "lisbon",
    "romania",
    "bucharest",
    "czech republic",
    "prague",
    "hungary",
    "budapest",
    "turkey",
    "istanbul",
    "egypt",
    "cairo",
    "south africa",
    "new zealand",
    "auckland",
    "wellington",
    "russia",
    "moscow",
    "ukraine",
    "kyiv",
]

SEARCH_TIME_BUDGET_SECONDS = 60

# Reused by any ATS fetcher that has to page through a loose full-text search
# (Workday, Amazon, Eightfold) rather than listing every job directly.
SEARCH_TERMS = [
    "intern",
    "internship",
    "co-op",
    "coop",
    "student",
    "summer",
    "fall",
    "winter",
]


def env_bool(name):
    return os.environ.get(name, "").strip().lower() in ["1", "true", "yes", "y"]


TEST_EMAIL_ONLY = env_bool("TEST_EMAIL_ONLY")
TEST_COMPANY = os.environ.get("TEST_COMPANY", "").strip().lower()
DRY_RUN = env_bool("DRY_RUN")
DEBUG_JOBS = env_bool("DEBUG_JOBS")


def has_keyword(text, keyword):
    text = str(text or "").lower()
    keyword = str(keyword or "").lower()
    pattern = rf"(?<![a-zA-Z0-9]){re.escape(keyword)}(?![a-zA-Z0-9])"
    return re.search(pattern, text) is not None


def get_matched_keywords(text, keywords):
    return [keyword for keyword in keywords if has_keyword(text, keyword)]


def get_json(url, params=None, timeout=45, attempts=3):
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(
                url,
                params=params,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=timeout,
            )
            response.raise_for_status()
            return response.json()

        except requests.exceptions.RequestException as error:
            last_error = error

            if attempt < attempts:
                wait_seconds = attempt * 5
                print(f"GET request failed. Retrying in {wait_seconds} seconds...")
                time.sleep(wait_seconds)

    raise last_error


REQUEST_INTERVAL_SECONDS = 1
DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 900
WORKDAY_RATE_LIMIT_COOLDOWN_SECONDS = 6 * 60 * 60
RATE_LIMIT_STATE_KEY = "_rate_limit_cooldowns"
request_locks = {}
next_request_at = {}
rate_limited_until = {}


class RateLimitDeferred(requests.exceptions.HTTPError):
    pass


def rate_limit_delay(response, default=DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS):
    retry_after = response.headers.get("Retry-After", "").strip()
    if not retry_after:
        return default
    if retry_after.isascii() and retry_after.isdecimal():
        return int(retry_after)
    try:
        retry_at = parsedate_to_datetime(retry_after)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return default


def paced_request(send, url, **kwargs):
    host = urlparse(url).hostname
    with request_locks.setdefault(host, threading.Lock()):
        now = time.monotonic()
        cooldown_until = rate_limited_until.get(host, 0)
        if time.time() < cooldown_until:
            retry_at = datetime.fromtimestamp(cooldown_until, timezone.utc).isoformat(timespec="seconds")
            raise RateLimitDeferred(f"Deferred after HTTP 429 until {retry_at}")
        delay = next_request_at.get(host, 0) - now
        if delay > 0:
            time.sleep(delay)
        response = send(url, **kwargs)
        now = time.monotonic()
        next_request_at[host] = now + REQUEST_INTERVAL_SECONDS
        if response.status_code == 429:
            default = (
                WORKDAY_RATE_LIMIT_COOLDOWN_SECONDS
                if host.endswith(".myworkdayjobs.com")
                else DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
            )
            delay = max(REQUEST_INTERVAL_SECONDS, rate_limit_delay(response, default))
            rate_limited_until[host] = time.time() + delay
        return response


def get_html(url, timeout=20, *, pace=False):
    kwargs = {"headers": {"User-Agent": "Mozilla/5.0"}, "timeout": timeout}
    response = paced_request(requests.get, url, **kwargs) if pace else requests.get(url, **kwargs)
    response.raise_for_status()
    return response.text


def application_link_status(url, timeout=10):
    # GET with stream=True instead of HEAD - some job-board CDNs mishandle
    # or block HEAD (405/406) even though the page loads fine on GET, and
    # streaming means we still don't pay for downloading the full body,
    # just enough to read the status line before closing the connection.
    if not url:
        return "missing"

    try:
        options = {
            "headers": {"User-Agent": "Mozilla/5.0"},
            "timeout": timeout,
            "allow_redirects": True,
            "stream": True,
        }
        host = urlparse(url).hostname or ""
        paced = host.endswith(".myworkdayjobs.com") or host == "www.linkedin.com"
        response = paced_request(requests.get, url, **options) if paced else requests.get(url, **options)
        response.close()
        # Access restrictions and service errors leave the application link
        # unverified. Only a missing or removed posting is conclusive.
        if response.status_code in {404, 410}:
            return "missing"
        return "reachable" if response.status_code < 400 else "unverified"
    except requests.exceptions.RequestException:
        # A failed check (timeout, DNS blip, connection reset) isn't proof
        # the link is broken - fail open rather than silently dropping a
        # real job because of an unrelated network hiccup.
        return "unverified"



def is_url_healthy(url, timeout=10):
    return application_link_status(url, timeout) != "missing"


def post_workday_json(url, json_body=None, attempts=2):
    for attempt in range(attempts):
        response = paced_request(
            requests.post,
            url,
            json=json_body,
            headers=REQUEST_HEADERS,
            timeout=(5, 8),
        )

        if attempt + 1 < attempts and response.status_code >= 500:
            time.sleep(8)
            continue

        response.raise_for_status()
        return response.json()


def fetch_workday_page(api_url, search_term, limit, offset):
    payloads = [
        {
            "appliedFacets": {},
            "limit": limit,
            "offset": offset,
            "searchText": search_term,
            "sortBy": "relevance",
        },
        {
            "appliedFacets": {},
            "limit": limit,
            "offset": offset,
            "searchText": search_term,
        },
        {
            "limit": limit,
            "offset": offset,
            "searchText": search_term,
            "sortBy": "relevance",
        },
        {
            "limit": limit,
            "offset": offset,
            "searchText": search_term,
        },
    ]

    last_error = None

    for payload in payloads:
        try:
            data = post_workday_json(api_url, json_body=payload)
            if isinstance(data, dict):
                if isinstance(data.get("jobPostings"), list):
                    if offset == 0 and not data["jobPostings"] and data.get("total", 0) > 0:
                        raise ValueError("Workday reported matches but returned an empty first page")
                    return data
                if data.get("total") == 0 and "jobPostings" not in data:
                    return {"jobPostings": []}
            raise ValueError("Workday returned an unexpected jobs response")
        except requests.exceptions.HTTPError as error:
            if error.response is None or error.response.status_code != 400:
                raise
            last_error = error

    raise last_error


US_CANADA_COUNTRY_PATTERN = re.compile(r"\b(?:united states|u\.?s\.?a?|canada)\b", re.IGNORECASE)
US_CANADA_REGION_PATTERN = re.compile(
    r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|"
    r"MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|"
    r"WI|WY|AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT|"
    r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|"
    r"district of columbia|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|"
    r"kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|"
    r"missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|"
    r"north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|"
    r"south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|"
    r"west virginia|wisconsin|wyoming|alberta|british columbia|manitoba|new brunswick|"
    r"newfoundland and labrador|nova scotia|northwest territories|nunavut|ontario|"
    r"prince edward island|québec|quebec|saskatchewan|yukon)\s*$",
    re.IGNORECASE,
)


def has_blocked_international_location(location, *, url_location=""):
    segments = [
        segment.strip()
        for segment in re.split(r"[|;\n]|\s+/\s+", location or "")
        if segment.strip()
    ]
    foreign_location_found = False
    for segment in [*segments, url_location]:
        if US_CANADA_COUNTRY_PATTERN.search(segment) or re.fullmatch(
            r"Paris,?\s+(?:TX|Texas|ON|Ontario)", segment, re.IGNORECASE
        ):
            if segment in segments:
                return False
            continue
        france_code = re.search(r"(?:^FR\s*[-–,]|[,/]\s*FR$|\(FR\)$|^FR$)", segment, re.IGNORECASE)
        foreign = bool(france_code) or any(
            has_keyword(segment, keyword) for keyword in BLOCKED_INTERNATIONAL_LOCATION_KEYWORDS
        )
        if foreign:
            foreign_location_found = True
        elif segment in segments and US_CANADA_REGION_PATTERN.search(segment):
            return False
    return foreign_location_found


def parse_relative_days_ago(text):
    text = re.sub(r"\s+", " ", text.strip().lower())
    text = text.removeprefix("posted ")

    if text in ("today", "just posted"):
        return 0

    if text == "yesterday":
        return 1

    match = re.match(r"a\s+(day|month|year)\s+ago", text)

    if match:
        unit = match.group(1)
        return {"day": 1, "month": 30, "year": 365}[unit]

    match = re.match(r"(\d+)(\+?)\s+(days?|months?|years?)\s+ago", text)

    if not match:
        return None

    count = int(match.group(1))
    unit = match.group(3).rstrip("s")
    days = count * {"day": 1, "month": 30, "year": 365}[unit]

    if match.group(2) == "+":
        # "30+ days ago" means "at least 30" (true age unknown and could be much
        # older) - nudge past the boundary rather than let it slip through.
        days += 1

    return days


def parse_job_datetime(value):
    if not value:
        return None

    if isinstance(value, (int, float)):
        timestamp = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(timestamp, tz=timezone.utc)

    value = str(value).strip()

    if value.isdigit():
        timestamp = int(value)
        timestamp = timestamp / 1000 if timestamp > 10_000_000_000 else timestamp
        return datetime.fromtimestamp(timestamp, tz=timezone.utc)

    days_ago = parse_relative_days_ago(value)

    if days_ago is not None:
        return datetime.now(timezone.utc) - timedelta(days=days_ago)

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # Date-only strings ("2026-05-29") parse as naive - assume UTC so the
        # comparison against MIN_UPDATED_DATE below doesn't raise TypeError.
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    normalized = re.sub(r"\s+", " ", value.strip())

    for date_format in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(normalized, date_format).replace(tzinfo=timezone.utc)
        except ValueError:
            continue

    return None


def is_recent_enough(job):
    job_date = parse_job_datetime(job.get("updated_at", ""))

    if job_date is None:
        return True

    return job_date >= MIN_UPDATED_DATE


def load_companies():
    with open(COMPANIES_FILE, mode="r", newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def filter_companies_for_test(companies):
    targets = {name.strip().casefold() for name in
               os.environ.get("TARGET_COMPANIES", "").split(",") if name.strip()}
    if targets:
        known = {row.get("company", "").strip().casefold() for row in companies}
        missing = targets - known
        if missing:
            raise ValueError(f"Unknown target companies: {', '.join(sorted(missing))}")
        companies = [row for row in companies
                     if row.get("company", "").strip().casefold() in targets]
        print(f"Targeted run. Checking {len(companies)} company row(s).")
        return companies

    if not TEST_COMPANY:
        return companies

    filtered_companies = [
        row for row in companies
        if TEST_COMPANY in row.get("company", "").strip().lower()
    ]

    print(f"TEST_COMPANY is on. Checking {len(filtered_companies)} matching company row(s).")

    return filtered_companies


def load_json_file(path, default_value):
    try:
        with open(path, "r", encoding="utf-8") as file:
            content = file.read().strip()

        if not content:
            return default_value

        return json.loads(content)

    except FileNotFoundError:
        return default_value


def save_json_file(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


def load_seen_jobs():
    data = load_json_file(SEEN_JOBS_FILE, {})

    if isinstance(data, dict):
        return data

    if isinstance(data, list):
        return {job_id: True for job_id in data}

    return {}


def save_seen_jobs(seen_jobs):
    save_json_file(SEEN_JOBS_FILE, seen_jobs)


def load_daily_state():
    data = load_json_file(DAILY_STATE_FILE, {})
    return data if isinstance(data, dict) else {}


def save_daily_state(daily_state):
    save_json_file(DAILY_STATE_FILE, daily_state)


def load_company_health():
    data = load_json_file(COMPANY_HEALTH_FILE, {})
    return data if isinstance(data, dict) else {}


def save_company_health(company_health):
    save_json_file(COMPANY_HEALTH_FILE, company_health)


def today_string():
    return datetime.now(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d")


def current_hour():
    return datetime.now(ZoneInfo(TIMEZONE)).hour


def get_today_state(daily_state):
    today = today_string()

    if today not in daily_state:
        daily_state[today] = {
            "new_jobs_found": 0,
            "daily_summary_sent": False,
        }

    return daily_state[today]


def get_pending_daily_summary_dates(daily_state):
    # Scheduled runs land irregularly, so a day can end without any run
    # landing in its post-DAILY_SUMMARY_HOUR window - checking only "today"
    # meant that day's summary would never fire. Checking every unsent day
    # (not just today) means whichever run happens to be first after a
    # missed day still catches up and sends it.
    today = today_string()
    hour = current_hour()

    pending = []

    for date, state in sorted(daily_state.items()):
        if state.get("daily_summary_sent"):
            continue

        if state.get("new_jobs_found", 0) != 0:
            continue

        day_has_ended = date < today or (date == today and hour >= DAILY_SUMMARY_HOUR)

        if day_has_ended:
            pending.append(date)

    return pending


def make_job(source, company, token, title, job_id, url, location="", updated_at="", **extra):
    job = {
        "source": source,
        "company": company,
        "token": token,
        "title": title or "",
        "id": str(job_id or url or title or ""),
        "updated_at": updated_at or "",
        "url": url or "",
        "location": location or "",
    }

    job.update(extra)
    return job


def is_internship_metadata(job):
    # Some companies (e.g. Jane Street) post internships under plain titles
    # like "Software Engineer" with no title keyword - Greenhouse's own
    # "Employment Type" metadata field is the only place it's marked.
    for field in job.get("metadata") or []:
        if field.get("name") == "Employment Type" and "intern" in str(field.get("value") or "").lower():
            return True
    return False


def fetch_greenhouse_jobs(company, token):
    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    data = get_json(url)
    clean_jobs = []

    for job in data.get("jobs", []):
        location_data = job.get("location") or {}

        if isinstance(location_data, dict):
            location = location_data.get("name", "")
        else:
            location = str(location_data)

        clean_jobs.append(
            make_job(
                source="greenhouse",
                company=company,
                token=token,
                title=job.get("title", ""),
                job_id=job.get("id", ""),
                updated_at=job.get("updated_at", ""),
                url=job.get("absolute_url", ""),
                location=location,
                is_internship_meta=is_internship_metadata(job),
            )
        )

    return clean_jobs


def fetch_lever_jobs(company, token):
    base_url = f"https://api.lever.co/v0/postings/{token}"

    clean_jobs = []
    skip = 0
    limit = 100

    while True:
        raw_jobs = get_json(
            base_url,
            params={
                "mode": "json",
                "skip": skip,
                "limit": limit,
            },
        )

        if not raw_jobs:
            break

        for job in raw_jobs:
            categories = job.get("categories") or {}

            if isinstance(categories, dict):
                location = categories.get("location", "")
                team = categories.get("team", "")
                commitment = categories.get("commitment", "")
            else:
                location = ""
                team = ""
                commitment = ""

            clean_jobs.append(
                make_job(
                    source="lever",
                    company=company,
                    token=token,
                    title=job.get("text", ""),
                    job_id=job.get("id", ""),
                    updated_at=job.get("updatedAt") or job.get("createdAt") or "",
                    url=job.get("hostedUrl", ""),
                    location=location,
                    team=team,
                    commitment=commitment,
                    is_internship_meta=has_keyword(commitment, "intern") or has_keyword(commitment, "internship"),
                )
            )

        if len(raw_jobs) < limit:
            break

        skip += limit

    return clean_jobs


def fetch_ashby_jobs(company, token, *, attempts=3):
    url = f"https://api.ashbyhq.com/posting-api/job-board/{token}"
    data = get_json(
        url,
        attempts=attempts,
        params={
            "includeCompensation": "true",
        },
    )

    clean_jobs = []

    for job in data.get("jobs", []):
        job_url = job.get("jobUrl", "")
        apply_url = job.get("applyUrl", "")

        clean_jobs.append(
            make_job(
                source="ashby",
                company=company,
                token=token,
                title=job.get("title", ""),
                job_id=job_url or apply_url or f"{company}:{job.get('title', '')}:{job.get('publishedAt', '')}",
                updated_at=job.get("publishedAt", ""),
                url=job_url or apply_url,
                location=job.get("location", ""),
                team=job.get("team", ""),
                department=job.get("department", ""),
                employment_type=job.get("employmentType", ""),
                workplace_type=job.get("workplaceType", ""),
                is_internship_meta=has_keyword(job.get("employmentType", ""), "intern"),
            )
        )

    return clean_jobs


def fetch_cursor_jobs(company, token):
    try:
        return fetch_ashby_jobs(company, token, attempts=1)
    except requests.exceptions.HTTPError as error:
        if error.response is None or error.response.status_code != 404:
            raise
        soup = BeautifulSoup(get_html("https://cursor.com/careers", timeout=10), "html.parser")
        open_roles = soup.find("h2", string=lambda value: value and value.strip() == "Open roles")
        empty_board = soup.find("p", string=lambda value: value and value.strip() == "No open positions at this time.")
        if open_roles and empty_board:
            print(f"{company}: official careers page reports zero open positions")
            return []
        raise ValueError("Cursor Ashby board returned HTTP 404 and official listings could not be read") from error


def get_workday_api_url(token):
    # Also returns "site" (e.g. "external_careers") - the API's own
    # externalPath field never includes it (just "/job/CORK-01/Intern_..."),
    # so building a browser-facing job URL from host + externalPath alone
    # 404s. The site segment has to be reinserted between them.
    parsed_url = urlparse(token)
    host = parsed_url.netloc
    path_parts = [part for part in parsed_url.path.split("/") if part]

    if not host:
        raise ValueError("Invalid Workday URL")

    if "/wday/cxs/" in token:
        # token is already a full API URL: https://{host}/wday/cxs/{tenant}/{site}/jobs
        site = token.rstrip("/").removesuffix("/jobs").rsplit("/", 1)[-1]
        return token, host, site

    if not path_parts:
        raise ValueError("Invalid Workday URL")

    tenant = host.split(".")[0]
    site = path_parts[0]

    return f"https://{host}/wday/cxs/{tenant}/{site}/jobs", host, site


AMBIGUOUS_WORKDAY_LOCATION_PATTERN = re.compile(
    r"(?:\d+|multiple|several)\s+locations?", re.IGNORECASE
)


def is_workday_location_placeholder(location):
    return not location.strip() or bool(
        AMBIGUOUS_WORKDAY_LOCATION_PATTERN.fullmatch(location.strip(" ()"))
    )


def workday_location_from_url(job_url):
    # Workday can use /job/title or /job/location/title. Only the latter
    # provides a location, so a country in the role title never affects filtering.
    job_path = urlparse(job_url).path.partition("/job/")[2]
    parts = job_path.strip("/").split("/")
    if len(parts) == 2:
        return re.sub(r"-+", " ", unquote(parts[0])).strip()
    return ""


def get_workday_job_info(api_url, external_path):
    if external_path.startswith(("http://", "https://")):
        external_path = "/job/" + urlparse(external_path).path.partition("/job/")[2]
    detail_url = api_url.removesuffix("/jobs") + external_path
    response = paced_request(requests.get, detail_url, headers=REQUEST_HEADERS, timeout=5)
    response.raise_for_status()
    return response.json().get("jobPostingInfo", {})


def resolve_workday_locations(api_url, external_path):
    # The detail endpoint expands the search API's "N Locations" placeholder.
    info = get_workday_job_info(api_url, external_path)
    locations = [info.get("location", "")] + (info.get("additionalLocations") or [])

    return " | ".join(location for location in locations if location)


def fetch_workday_jobs(company, token):
    api_url, host, site = get_workday_api_url(token)

    clean_jobs = []
    seen_urls = set()
    can_resolve_locations = True
    # Workday tenants reject limit > 20 with a flat HTTP 400.
    limit = 20
    start_time = time.monotonic()

    for search_term in SEARCH_TERMS:
        print(f"{company}: searching Workday for '{search_term}'")
        offset = 0

        while True:
            # Some Workday boards treat terms like "co-op" as an almost-unfiltered
            # match (thousands of hits). Bail on time, not page count, so a
            # pathological term can't hang the whole run.
            if time.monotonic() - start_time > SEARCH_TIME_BUDGET_SECONDS:
                if clean_jobs:
                    print(f"{company}: Workday time budget exceeded, stopping early")
                    return clean_jobs
                raise TimeoutError("Workday search time budget exceeded; coverage incomplete")

            try:
                data = fetch_workday_page(api_url, search_term, limit, offset)
            except requests.exceptions.HTTPError as error:
                if clean_jobs and (
                    isinstance(error, RateLimitDeferred)
                    or (error.response is not None and error.response.status_code == 429)
                ):
                    print(f"{company}: Workday rate limit reached; keeping collected jobs")
                    return clean_jobs
                raise
            raw_jobs = data["jobPostings"]

            if not raw_jobs:
                break

            for job in raw_jobs:
                title = job.get("title", "")
                external_path = job.get("externalPath", "")

                if external_path.startswith("http"):
                    job_url = external_path
                else:
                    job_url = f"https://{host}/{site}{external_path}"

                if job_url in seen_urls:
                    continue

                seen_urls.add(job_url)

                workday_job = make_job(
                    source="workday",
                    company=company,
                    token=token,
                    title=title,
                    job_id=external_path or job_url or title,
                    updated_at=job.get("postedOn", ""),
                    url=job_url,
                    location=job.get("locationsText") or "",
                )
                location = workday_job["location"]
                if (
                    can_resolve_locations
                    and external_path
                    and is_workday_location_placeholder(location)
                    and is_relevant_job(workday_job)[0]
                ):
                    try:
                        workday_job["location"] = resolve_workday_locations(api_url, external_path) or location
                    except requests.exceptions.HTTPError as error:
                        if isinstance(error, RateLimitDeferred) or (
                            error.response is not None and error.response.status_code == 429
                        ):
                            can_resolve_locations = False
                    except requests.exceptions.RequestException:
                        pass

                url_location = workday_location_from_url(job_url)
                workday_job["url_location"] = url_location
                if is_workday_location_placeholder(workday_job["location"]):
                    workday_job["location"] = url_location or location

                clean_jobs.append(workday_job)

            if len(raw_jobs) < limit:
                break

            offset += limit

    return clean_jobs


def fetch_snap_jobs(company, token):
    soup = BeautifulSoup(get_html(token), "html.parser")

    clean_jobs = []
    seen_urls = set()

    for link in soup.find_all("a"):
        title = link.get_text(" ", strip=True)
        href = link.get("href", "")

        if not title or not href:
            continue

        parent = link.find_parent(["tr", "li", "div"])
        row_text = parent.get_text(" ", strip=True) if parent else title
        row_text = " ".join(row_text.split())

        # Skip nav/footer links.
        if "Regular" not in row_text and "Intern" not in row_text:
            continue

        job_url = urljoin(token, href)

        if job_url in seen_urls:
            continue

        seen_urls.add(job_url)
        details = row_text.replace(title, "", 1).strip()

        clean_jobs.append(
            make_job(
                source="custom/snap",
                company=company,
                token=token,
                title=title,
                job_id=job_url,
                url=job_url,
                location=details,
            )
        )

    return clean_jobs


def fetch_pinpoint_jobs(company, token):
    url = token.rstrip("/") + ".json"
    data = get_json(url)

    clean_jobs = []

    for job in data.get("data", []):
        location_data = job.get("location") or {}
        location = location_data.get("name", "") if isinstance(location_data, dict) else str(location_data)
        employment_type = f"{job.get('employment_type', '')} {job.get('employment_type_text', '')}"

        clean_jobs.append(
            make_job(
                source="custom/pinpoint",
                company=company,
                token=token,
                title=job.get("title", ""),
                job_id=job.get("id", ""),
                updated_at=job.get("published_at") or job.get("created_at") or "",
                url=job.get("url", ""),
                location=location,
                employment_type=employment_type.strip(),
                is_internship_meta=has_keyword(employment_type, "intern") or has_keyword(employment_type, "internship"),
            )
        )

    return clean_jobs


RIPPLING_ALGOLIA_URL = "https://6fnax3tbef-dsn.algolia.net/1/indexes/*/queries"
RIPPLING_ALGOLIA_HEADERS = {
    "x-algolia-api-key": "416caa4690f002ff6fe4a2097623640b",
    "x-algolia-application-id": "6FNAX3TBEF",
    "Content-Type": "application/json",
}


def fetch_rippling_jobs(company, token):
    # Rippling's own careers page runs on Rippling's own ATS product, whose
    # search is a public-key Algolia index - no browser needed.
    clean_jobs = []
    seen_ids = set()

    for search_term in SEARCH_TERMS:
        page = 0

        while True:
            response = requests.post(
                RIPPLING_ALGOLIA_URL,
                headers=RIPPLING_ALGOLIA_HEADERS,
                json={
                    "requests": [
                        {
                            "indexName": "careers_en-US_production",
                            "query": search_term,
                            "hitsPerPage": 50,
                            "page": page,
                        }
                    ]
                },
                timeout=20,
            )
            response.raise_for_status()
            result = response.json()["results"][0]
            hits = result.get("hits", [])

            if not hits:
                break

            for hit in hits:
                job_id = hit.get("objectID", "")

                if job_id in seen_ids:
                    continue

                seen_ids.add(job_id)

                locations = hit.get("locations") or []
                location = " | ".join(
                    f"{loc.get('name', '')}, {loc.get('country', '')}".strip(", ")
                    for loc in locations
                ) or ", ".join(hit.get("locationNames") or [])

                clean_jobs.append(
                    make_job(
                        source="custom/rippling",
                        company=company,
                        token=token,
                        title=hit.get("name", ""),
                        job_id=job_id,
                        url=hit.get("url", ""),
                        location=location,
                    )
                )

            if page + 1 >= result.get("nbPages", 1):
                break

            page += 1

    return clean_jobs


def fetch_gresearch_jobs(company, token):
    soup = BeautifulSoup(get_html(token), "html.parser")

    clean_jobs = []

    for link in soup.select("a.c-vacancy-result"):
        title_el = link.select_one(".c-vacancy-result__title")
        location_el = link.select_one(".c-vacancy-result__location")
        job_url = link.get("href", "")

        if not title_el or not job_url:
            continue

        clean_jobs.append(
            make_job(
                source="custom/gresearch",
                company=company,
                token=token,
                title=title_el.get_text(strip=True),
                job_id=job_url,
                url=job_url,
                location=location_el.get_text(strip=True) if location_el else "",
            )
        )

    return clean_jobs


# Uber's job search API sits behind bot-detection that a bare "Mozilla/5.0"
# UA doesn't satisfy - needs a realistic browser UA and a session cookie from
# an actual page load first, or it intermittently 403s.
UBER_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def fetch_uber_jobs(company, token):
    session = requests.Session()
    session.headers.update({"User-Agent": UBER_BROWSER_USER_AGENT})
    session.get(token, timeout=20)

    search_url = urljoin(token, "/api/jobs/search/")
    clean_jobs = []
    seen_ids = set()

    for search_term in SEARCH_TERMS:
        page = 0

        while True:
            response = session.get(
                search_url,
                params={"search": search_term, "locale": "en", "page": page},
                headers={"Accept": "application/json", "Referer": token},
                timeout=20,
            )
            response.raise_for_status()
            data = response.json()
            jobs = data.get("jobs", [])

            if not jobs:
                break

            for job in jobs:
                job_id = job.get("Id") or job.get("Reference")

                if job_id in seen_ids:
                    continue

                seen_ids.add(job_id)

                locations = job.get("Locations") or []
                location = " | ".join(
                    f"{loc.get('City', '')}, {loc.get('Country', '')}".strip(", ")
                    for loc in locations
                )
                url_info = (job.get("Urls") or [{}])[0]
                job_url = urljoin(token, url_info.get("Url", ""))

                clean_jobs.append(
                    make_job(
                        source="custom/uber",
                        company=company,
                        token=token,
                        title=job.get("Title", ""),
                        job_id=job_id,
                        updated_at=job.get("DisplayDate", ""),
                        url=job_url,
                        location=location,
                    )
                )

            if page + 1 >= data.get("totalPages", 1):
                break

            page += 1

    return clean_jobs


def fetch_amazon_jobs(company, token):
    url = "https://www.amazon.jobs/en/search.json"
    limit = 100

    clean_jobs = []
    seen_ids = set()
    start_time = time.monotonic()

    for search_term in SEARCH_TERMS:
        for country in ("USA", "CAN"):
            offset = 0

            while True:
                if time.monotonic() - start_time > SEARCH_TIME_BUDGET_SECONDS:
                    print(f"{company}: search time budget exceeded, stopping early")
                    return clean_jobs

                data = get_json(
                    url,
                    params={
                        "base_query": search_term,
                        "result_limit": limit,
                        "offset": offset,
                        "country": country,
                        "sort": "recent",
                    },
                )
                raw_jobs = data.get("jobs", [])

                if not raw_jobs:
                    break

                for job in raw_jobs:
                    job_id = job.get("id", "")

                    if job_id in seen_ids:
                        continue

                    seen_ids.add(job_id)

                    clean_jobs.append(
                        make_job(
                            source="custom/amazon",
                            company=company,
                            token=token,
                            title=job.get("title", ""),
                            job_id=job_id,
                            updated_at=job.get("posted_date", ""),
                            url=urljoin(url, job.get("job_path", "")),
                            location=job.get("normalized_location", ""),
                        )
                    )

                if len(raw_jobs) < limit:
                    break

                offset += limit

    return clean_jobs


def get_eightfold_api_url(token):
    parsed_url = urlparse(token)
    domain = parse_qs(parsed_url.query).get("domain", [""])[0]

    if not parsed_url.netloc or not domain:
        raise ValueError("Invalid Eightfold URL: expected a ?domain=... query param")

    return f"https://{parsed_url.netloc}/api/apply/v2/jobs", domain


def fetch_eightfold_jobs(company, token):
    api_url, domain = get_eightfold_api_url(token)
    # Eightfold caps page size at 10 regardless of the "num" requested.
    limit = 10

    clean_jobs = []
    seen_ids = set()
    start_time = time.monotonic()

    for search_term in SEARCH_TERMS:
        start = 0

        while True:
            if time.monotonic() - start_time > SEARCH_TIME_BUDGET_SECONDS:
                print(f"{company}: search time budget exceeded, stopping early")
                return clean_jobs

            data = get_json(
                api_url,
                params={"domain": domain, "start": start, "num": limit, "query": search_term},
            )
            positions = data.get("positions", [])

            if not positions:
                break

            for position in positions:
                position_id = position.get("id", "")

                if position_id in seen_ids:
                    continue

                seen_ids.add(position_id)

                clean_jobs.append(
                    make_job(
                        source="custom/eightfold",
                        company=company,
                        token=token,
                        title=position.get("name", ""),
                        job_id=position_id,
                        updated_at=position.get("t_update", ""),
                        url=position.get("canonicalPositionUrl", ""),
                        location=position.get("location", ""),
                    )
                )

            if len(positions) < limit:
                break

            start += limit

    return clean_jobs


def fetch_workable_jobs(company, token):
    url = f"https://apply.workable.com/api/v1/widget/accounts/{token}"
    data = get_json(url)

    clean_jobs = []

    for job in data.get("jobs", []):
        locations = job.get("locations") or []
        location = " | ".join(
            f"{loc.get('city', '')}, {loc.get('country', '')}".strip(", ")
            for loc in locations
        )

        employment_type = job.get("employment_type", "")

        clean_jobs.append(
            make_job(
                source="custom/workable",
                company=company,
                token=token,
                title=job.get("title", ""),
                job_id=job.get("shortcode", ""),
                updated_at=job.get("published_on", ""),
                url=job.get("url", ""),
                location=location,
                employment_type=employment_type,
                is_internship_meta=has_keyword(employment_type, "intern") or has_keyword(employment_type, "internship"),
            )
        )

    return clean_jobs


GEM_GRAPHQL_URL = "https://jobs.gem.com/api/public/graphql/batch"
GEM_JOB_BOARD_LIST_QUERY = """query JobBoardList($boardId: String!) {
  oatsExternalJobPostings(boardId: $boardId) {
    jobPostings {
      id
      extId
      title
      locations {
        name
        city
        isoCountry
      }
    }
  }
}"""


def fetch_gem_jobs(company, token):
    response = requests.post(
        GEM_GRAPHQL_URL,
        json=[{"operationName": "JobBoardList", "variables": {"boardId": token}, "query": GEM_JOB_BOARD_LIST_QUERY}],
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        timeout=20,
    )
    response.raise_for_status()
    postings = response.json()[0]["data"]["oatsExternalJobPostings"]["jobPostings"]

    clean_jobs = []

    for job in postings:
        locations = job.get("locations") or []
        location = " | ".join(
            f"{loc.get('city', '')}, {loc.get('name', '')}".strip(", ")
            for loc in locations
        )
        ext_id = job.get("extId", "")

        clean_jobs.append(
            make_job(
                source="custom/gem",
                company=company,
                token=token,
                title=job.get("title", ""),
                job_id=ext_id,
                url=f"https://jobs.gem.com/{token}/{ext_id}",
                location=location,
            )
        )

    return clean_jobs


def fetch_jibe_jobs(company, token):
    # Some iCIMS customers (e.g. AMD) run a Jibe-powered branded career site
    # with a clean, unauthenticated JSON API at {site}/api/jobs - no keyword
    # search needed, just paginate through it like Greenhouse/Lever. Pages
    # are 1-indexed via "page", not an item "offset" - the "offset" param
    # name is silently ignored by the API and just re-returns page 1 every
    # time, which would infinite-loop if terminating on "fewer than `limit`
    # jobs back" (verified empty response past the real last page instead).
    # seen_ids dedup + a hard page cap stay on as backstops regardless.
    base_url = token.rstrip("/") + "/api/jobs"
    limit = 100
    page = 1
    max_pages = 50
    seen_ids = set()
    clean_jobs = []

    for _ in range(max_pages):
        data = get_json(base_url, params={"limit": limit, "page": page})
        jobs = data.get("jobs", [])

        if not jobs:
            break

        new_this_page = 0

        for job in jobs:
            info = job.get("data") or {}
            job_id = info.get("req_id", "")

            if job_id in seen_ids:
                continue

            seen_ids.add(job_id)
            new_this_page += 1

            location = ", ".join(part for part in (info.get("city", ""), info.get("country", "")) if part)
            categories = ", ".join(c.get("name", "") for c in (info.get("categories") or []))

            clean_jobs.append(
                make_job(
                    source="custom/jibe",
                    company=company,
                    token=token,
                    title=info.get("title", ""),
                    job_id=job_id,
                    updated_at=info.get("posted_date", ""),
                    url=info.get("apply_url", ""),
                    location=location,
                    categories=categories,
                    is_internship_meta=has_keyword(categories, "intern"),
                )
            )

        if new_this_page == 0:
            break

        if len(jobs) < limit:
            break

        page += 1

    return clean_jobs


def fetch_aurora_jobs(company, token):
    # Aurora migrated off Greenhouse to Ashby at some point (the old
    # "aurorainnovation" board token now 404s), but their own site exposes
    # a clean, self-hosted, pre-aggregated endpoint - a direct passthrough
    # of the underlying Ashby data (applyLink even carries an ashby_jid),
    # so no pagination or per-company Ashby token needed.
    data = get_json(token)
    clean_jobs = []

    for job in data.get("jobs", []):
        employment_type = job.get("employmentType", "")

        clean_jobs.append(
            make_job(
                source="custom/aurora",
                company=company,
                token=token,
                title=job.get("title", ""),
                job_id=job.get("id", ""),
                updated_at=job.get("updatedAt") or job.get("publishedDate", ""),
                url=job.get("applyLink", ""),
                location=" | ".join(job.get("locations") or []),
                employment_type=employment_type,
                is_internship_meta=has_keyword(employment_type, "intern"),
            )
        )

    return clean_jobs


LINKEDIN_SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"


def parse_linkedin_jobs(html, company, token):
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div.base-search-card")
    if not cards:
        # The guest endpoint returns only a doctype/comment on an empty page.
        if not soup.get_text(strip=True) and soup.find(True) is None:
            return [], 0
        raise ValueError("LinkedIn returned an unrecognized page instead of job cards")
    jobs = []
    for card in cards:
        title = card.select_one("h3.base-search-card__title")
        employer = card.select_one("h4 a")
        location = card.select_one(".job-search-card__location")
        urn = re.fullmatch(r"urn:li:jobPosting:(\d+)", card.get("data-entity-urn", ""))
        if title is None or employer is None or location is None or urn is None:
            raise ValueError("LinkedIn job card is missing required fields")
        employer_url = urlparse(employer.get("href", ""))
        if employer_url.hostname not in ("www.linkedin.com", "linkedin.com") or employer_url.path.rstrip("/") != "/company/linkedin":
            raise ValueError("LinkedIn employer filter returned a different company")
        date = card.select_one("time[datetime]")
        jobs.append(make_job("custom/linkedin", company, token,
                             title.get_text(" ", strip=True), urn.group(1),
                             f"https://www.linkedin.com/jobs/view/{urn.group(1)}/",
                             location=location.get_text(" ", strip=True),
                             updated_at=date.get("datetime", "") if date else ""))
    return jobs, len(cards)


def fetch_linkedin_jobs(company, token):
    if token != "1337":
        raise ValueError("LinkedIn employer source requires company ID 1337")
    clean_jobs = {}
    start_time = time.monotonic()
    for location in ("United States", "Canada"):
        for term in ("intern", "student", "co-op"):
            offset = 0
            query_ids = set()
            while True:
                if time.monotonic() - start_time > SEARCH_TIME_BUDGET_SECONDS:
                    raise TimeoutError("LinkedIn search time budget exceeded; coverage incomplete")
                url = LINKEDIN_SEARCH_URL + "?" + urlencode({
                    "f_C": token, "keywords": term, "location": location, "start": offset})
                try:
                    html = get_html(url, pace=True)
                except requests.exceptions.HTTPError as error:
                    if clean_jobs and error.response is not None and error.response.status_code == 429:
                        print(f"{company}: LinkedIn rate limit reached; keeping collected jobs")
                        return list(clean_jobs.values())
                    raise
                jobs, count = parse_linkedin_jobs(html, company, token)
                if not count:
                    break
                ids = {job["id"] for job in jobs}
                # Listings can shift between pages, so some overlap is normal.
                # A page with nothing new means pagination is stuck.
                if ids <= query_ids:
                    raise ValueError("LinkedIn pagination repeated job IDs")
                query_ids.update(ids)
                clean_jobs.update((job["id"], job) for job in jobs)
                offset += count
    return list(clean_jobs.values())


GOOGLE_CAREERS_URL = "https://www.google.com/about/careers/applications/jobs/results/"


def parse_google_jobs(html, company, token):
    """Read public search cards; fail visibly if the expected layout changes."""
    soup = BeautifulSoup(html, "html.parser")
    jobs = []
    for heading in soup.select("li h3"):
        card = heading.find_parent("li")
        link = next((a for a in card.select("a[href]")
                     if re.search(r"(?:^|/)jobs/results/\d+-", a["href"])), None)
        if link is None:
            raise ValueError("Google job card is missing its application link")
        match = re.search(r"jobs/results/(\d+)-", link["href"])
        locations = [span.get_text(" ", strip=True).lstrip("; ")
                     for span in card.select("span.r0wTof")]
        locations = list(dict.fromkeys(locations))
        if not locations:
            raise ValueError("Google job card is missing location information")
        url = urljoin("https://www.google.com/about/careers/applications/", link["href"])
        url = url.split("?", 1)[0]
        jobs.append(make_job("custom/google", company, token,
                             heading.get_text(" ", strip=True), match.group(1), url,
                             location=" | ".join(locations)))
    text = soup.get_text(" ", strip=True)
    if not jobs:
        if soup.find(string=lambda value: value and value.strip() == "No results"):
            return [], 0
        raise ValueError("Google careers page has no recognizable results or empty-state marker")
    count = re.search(r"Showing [\d,]+ to ([\d,]+) of ([\d,]+) rows", text)
    if not count:
        raise ValueError("Google careers pagination information is missing")
    return jobs, int(count.group(2).replace(",", ""))


def fetch_google_jobs(company, token):
    if token.rstrip("/") != GOOGLE_CAREERS_URL.rstrip("/"):
        raise ValueError("Expected the official Google Careers search URL")
    clean_jobs = {}
    start_time = time.monotonic()
    for location in ("United States", "Canada"):
        for term in ("intern", "student", "co-op"):
            page = 1
            fetched = 0
            query_ids = set()
            while True:
                if time.monotonic() - start_time > SEARCH_TIME_BUDGET_SECONDS:
                    raise TimeoutError("Google search time budget exceeded; coverage incomplete")
                url = token + "?" + urlencode(dict(q=term, location=location, sort_by="date", page=page))
                jobs, total = parse_google_jobs(get_html(url), company, token)
                if not jobs:
                    if page > 1:
                        raise ValueError("Google pagination ended before all advertised jobs were read")
                    break
                ids = {job["id"] for job in jobs}
                if ids & query_ids:
                    raise ValueError("Google pagination repeated job IDs")
                query_ids.update(ids)
                fetched += len(jobs)
                clean_jobs.update((job["id"], job) for job in jobs)
                if fetched >= total:
                    break
                page += 1
    return list(clean_jobs.values())


def fetch_boston_dynamics_jobs(company, token):
    response = paced_request(requests.get, token, timeout=10)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    pagination = soup.select_one(".Careers-pagination__mobile")
    pages = 1
    if pagination:
        page_count = re.fullmatch(r"Page 1 of (\d+)", pagination.get_text(" ", strip=True))
        if not page_count:
            raise ValueError("Boston Dynamics returned unrecognized job pagination")
        pages = int(page_count.group(1))

    jobs = {}
    for page in range(1, pages + 1):
        if page > 1:
            response = paced_request(
                requests.post,
                urljoin(token, "/wp-admin/admin-ajax.php"),
                data={
                    "action": "clickedContent",
                    "paged": page,
                    "searchTerm": "",
                    "location": "",
                    "timeType": "",
                    "jobType": "",
                    "jobFamily": "",
                },
                timeout=10,
            )
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")

        cards = soup.select(".Careers-listing > li")
        if not cards:
            raise ValueError(f"Boston Dynamics returned no job cards on page {page}")
        for card in cards:
            link = card.select_one("a.Careers-title[href]")
            location = card.select_one(".Careers-location")
            if link is None or location is None:
                raise ValueError("Boston Dynamics returned an incomplete job card")
            url = link["href"]
            parsed = urlparse(url)
            prefix = "/Boston_Dynamics"
            if parsed.hostname != "bostondynamics.wd1.myworkdayjobs.com" or not parsed.path.startswith(prefix + "/job/"):
                raise ValueError("Boston Dynamics returned an unexpected application link")
            job_id = parsed.path.removeprefix(prefix)
            jobs[job_id] = make_job(
                "workday", company, token, link.get_text(" ", strip=True), job_id, url,
                location=location.get_text(" ", strip=True),
            )
    return list(jobs.values())


def fetch_synopsys_jobs(company, token):
    jobs = {}
    page = 1

    while True:
        url = f"{token}?{urlencode({'k': 'intern', 'p': page})}"
        soup = BeautifulSoup(get_html(url, timeout=10), "html.parser")
        results = soup.select_one("#search-results")
        if (
            results is None
            or results.get("data-keywords") != "intern"
            or int(results.get("data-current-page", 0)) != page
        ):
            raise ValueError(f"Synopsys returned unexpected search results for page {page}")

        links = results.select("a.sr-job-link[data-job-id][href]")
        if not links and int(results.get("data-total-job-results", 0)):
            raise ValueError(f"Synopsys returned no job cards on page {page}")
        for link in links:
            title = link.select_one("h2")
            location = link.select_one(".job-location")
            posted = link.select_one(".job-date-posted")
            if title is None or location is None:
                raise ValueError("Synopsys returned an incomplete job card")
            date_text = posted.get_text(" ", strip=True).removeprefix("Posted:").strip() if posted else ""
            posted_date = datetime.strptime(date_text, "%m/%d/%Y").date().isoformat() if date_text else ""
            job_id = link["data-job-id"]
            jobs[job_id] = make_job(
                "custom/synopsys", company, token, title.get_text(" ", strip=True),
                job_id, urljoin(token, link["href"]),
                location=location.get_text(" ", strip=True), updated_at=posted_date,
            )

        if page >= int(results["data-total-pages"]):
            return list(jobs.values())
        page += 1


FETCHERS = {
    "custom/linkedin": fetch_linkedin_jobs,
    "custom/google": fetch_google_jobs,
    "greenhouse": fetch_greenhouse_jobs,
    "lever": fetch_lever_jobs,
    "ashby": fetch_ashby_jobs,
    "custom/cursor": fetch_cursor_jobs,
    "workday": fetch_workday_jobs,
    "custom/boston-dynamics": fetch_boston_dynamics_jobs,
    "custom/snap": fetch_snap_jobs,
    "custom/pinpoint": fetch_pinpoint_jobs,
    "custom/amazon": fetch_amazon_jobs,
    "custom/eightfold": fetch_eightfold_jobs,
    "custom/rippling": fetch_rippling_jobs,
    "custom/gresearch": fetch_gresearch_jobs,
    "custom/uber": fetch_uber_jobs,
    "custom/workable": fetch_workable_jobs,
    "custom/gem": fetch_gem_jobs,
    "custom/jibe": fetch_jibe_jobs,
    "custom/synopsys": fetch_synopsys_jobs,
    "custom/aurora": fetch_aurora_jobs,
}


def fetch_jobs_for_company(row):
    company = row.get("company", "").strip()
    ats_type = row.get("ats_type", "").strip().lower()
    token = row.get("ats_token", "").strip()

    fetcher = FETCHERS.get(ats_type)

    if fetcher is None:
        print(f"Skipping {company}: ATS type '{ats_type}' is not supported yet.")
        return []

    if not token:
        print(f"Skipping {company}: missing ATS token or URL.")
        return []

    return fetcher(company, token)


def requires_graduate_degree(description):
    soup = BeautifulSoup(description or "", "html.parser")
    qualifications = soup.find_all(["li", "p"]) or [soup]
    for item in qualifications:
        text = item.get_text(" ", strip=True).casefold()
        requirement = re.match(
            r"^(?:(?:candidates?|applicants?)\s+)?must\s+"
            r"(?:be (?:currently )?(?:pursuing|enrolled in|working towards?)|hold|have)\s+"
            r"(?:an?\s+)?(?:master(?:'s|’s|s)?|ph\.?d\.?|doctorate)\b",
            text,
        )
        if requirement and not re.search(
            r"\b(?:bachelor(?:'s|’s|s)?|undergraduate|b\.?s\.?|b\.?a\.?|equivalent experience)\b", text
        ):
            return True
    return False


def job_filter_result(job):
    title = job.get("title", "").lower()
    location = job.get("location", "")

    if any(has_keyword(title, keyword) for keyword in BLOCKED_TITLE_KEYWORDS):
        return "title_excluded", []

    # Intel confirmed this requisition requires graduate enrollment, even
    # though its title omits the degree level and details can return HTTP 429.
    if job.get("company") == "Intel" and any(
        has_keyword(job.get(field), "JR0287640") for field in ("id", "url")
    ):
        return "graduate_only", []

    if has_blocked_international_location(location, url_location=job.get("url_location", "")):
        return "foreign_location", []

    if not is_recent_enough(job):
        return "posting_too_old", []

    intern_matches = get_matched_keywords(title, INTERN_KEYWORDS)
    role_matches = get_matched_keywords(title, ROLE_KEYWORDS)

    matched_keywords = sorted(set(intern_matches + role_matches))

    if not intern_matches and job.get("is_internship_meta"):
        matched_keywords = sorted(set(matched_keywords + ["employment type: internship"]))

    is_internship = bool(intern_matches) or job.get("is_internship_meta", False)
    if not is_internship:
        return "not_an_internship", matched_keywords
    if not role_matches:
        return "unmatched_role", matched_keywords
    return "matched", matched_keywords


def is_relevant_job(job):
    result, keywords = job_filter_result(job)
    return result == "matched", keywords


def make_seen_key(job):
    return f"{job['source']}:{job['company']}:{job['id']}"


def evaluate_alert(job, seen_jobs, *, api_checks):
    decision, keywords = job_filter_result(job)
    result = {
        "decision": decision,
        "matched_keywords": keywords,
        "application_link": "not_checked",
        "graduate_requirement": "not_checked",
    }
    if decision != "matched":
        return result

    if make_seen_key(job) in seen_jobs:
        result["decision"] = "already_seen"
        return result

    if api_checks and job["company"] == "Intel" and job["source"] == "workday":
        api_url, _, _ = get_workday_api_url(job["token"])
        try:
            info = get_workday_job_info(api_url, job["id"])
        except requests.exceptions.RequestException:
            info = {}
        description = info.get("jobDescription")
        result["graduate_requirement"] = "unverified" if not description else "checked"
        if requires_graduate_degree(description):
            result.update(decision="graduate_only", graduate_requirement="required")
            return result

    if api_checks:
        result["application_link"] = application_link_status(job.get("url", ""))
        if result["application_link"] == "missing" and job["source"] == "greenhouse":
            # Some employers' own pages 404 for every role (Wing) while the
            # Greenhouse application form is still live.
            form_url = f"https://job-boards.greenhouse.io/embed/job_app?for={job['token']}&token={job['id']}"
            if application_link_status(form_url) == "reachable":
                job["url"] = form_url
                result["application_link"] = "reachable"
        if result["application_link"] == "missing":
            result["decision"] = "missing_application_link"
            return result

    result["decision"] = "would_alert"
    return result


def load_workday_snapshot():
    data = load_json_file(WORKDAY_SNAPSHOT_FILE, {})
    companies = data.get("companies", {}) if isinstance(data, dict) else {}
    oldest = datetime.now(timezone.utc) - WORKDAY_SNAPSHOT_MAX_AGE
    return {
        company: entry["jobs"]
        for company, entry in companies.items()
        if datetime.fromisoformat(entry["fetched_at"]) >= oldest
    }


def evaluate_snapshot_job(job, seen_jobs):
    result = evaluate_alert(job, seen_jobs, api_checks=False)
    if result["decision"] == "would_alert":
        result.update(job.get("snapshot_check", {}))
    return result


def fetch_one_company(row):
    # Pure I/O, no shared state - safe to run concurrently. Each company's
    # ATS calls its own host, and requests.get() manages its own connection
    # per call, so nothing here needs a lock.
    try:
        return row, fetch_jobs_for_company(row), None
    except Exception as error:
        return row, None, error


def find_new_jobs(companies, seen_jobs, snapshot=None):
    snapshot = snapshot or {}
    new_jobs = []
    errors = []
    company_results = []

    stats = {
        "companies_checked": 0,
        "total_jobs_fetched": 0,
        "relevant_jobs_found": 0,
    }

    # Companies used to be fetched one at a time, so a handful of slow,
    # sequential-search ATS calls (Workday, Amazon, Eightfold, Rippling,
    # Uber) serialized behind ~100 fast ones and stretched a run from ~40s
    # to 7+ minutes. Fetching concurrently overlaps that network wait
    # instead of stacking it - executor.map preserves company order in the
    # results, so everything below (seen_jobs, matched_keywords, sorting)
    # is untouched and runs single-threaded exactly as before.
    def fetch(row):
        company = row.get("company", "").strip()
        if row.get("ats_type", "").strip().lower() == "workday" and company in snapshot:
            print(f"{company}: using the Workday check from the home computer")
            return row, snapshot[company], None
        return fetch_one_company(row)

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        fetch_results = list(executor.map(fetch, companies))

    for row, jobs, error in fetch_results:
        company = row.get("company", "").strip()
        priority = row.get("priority", "").strip().lower()

        if isinstance(error, RateLimitDeferred):
            print(f"{company}: {error}")
            continue

        if error is not None:
            error_message = f"{company}: {error}"
            errors.append(error_message)
            company_results.append({"company": company, "job_count": 0, "error": error_message})
            print(f"ERROR: {error_message}")
            continue

        stats["companies_checked"] += 1
        stats["total_jobs_fetched"] += len(jobs)
        company_results.append({"company": company, "job_count": len(jobs), "error": None})

        print(f"{company}: found {len(jobs)} jobs")

        for job in jobs:
            job["priority"] = priority

            if DEBUG_JOBS:
                print(f"JOB: {job['company']} | {job.get('title', '')} | {job.get('location', '')}")

            if job["source"] == "workday" and company in snapshot:
                result = evaluate_snapshot_job(job, seen_jobs)
            else:
                result = evaluate_alert(job, seen_jobs, api_checks=True)
            decision = result["decision"]
            if decision == "graduate_only" and result["graduate_requirement"] == "required":
                print(f"GRADUATE ONLY (skipping): {company} - {job['title']}")
            if decision == "missing_application_link":
                print(f"BROKEN LINK (skipping, will retry next run): {job['company']} - {job['title']} - {job.get('url', '')}")
            if decision in {"already_seen", "missing_application_link", "would_alert"}:
                stats["relevant_jobs_found"] += 1
            if decision != "would_alert":
                continue

            seen_key = make_seen_key(job)
            job["matched_keywords"] = result["matched_keywords"]
            job["seen_key"] = seen_key
            new_jobs.append(job)

            if not DRY_RUN:
                seen_jobs[seen_key] = {
                    "company": job["company"],
                    "title": job["title"],
                    "url": job["url"],
                    "updated_at": job["updated_at"],
                }

            print(f"NEW: {job['company']} - {job['title']}")

    priority_order = {
        "high": 0,
        "medium": 1,
        "low": 2,
    }

    new_jobs.sort(
        key=lambda job: (
            priority_order.get(job.get("priority", ""), 99),
            job.get("company", ""),
            job.get("title", ""),
        )
    )

    return new_jobs, errors, stats, company_results


def update_company_health(company_health, company_results):
    # Distinguishes "genuinely broken" (Aurora-style: was returning jobs,
    # dropped to zero) from "legitimately has nothing posted right now"
    # (SSI/Mistral: added with zero jobs and have never had any) - only
    # the former should ever alert, so a company with no track record of
    # a nonzero fetch can't trigger this no matter how long it stays quiet.
    today = today_string()
    newly_flagged = []

    for result in company_results:
        company = result["company"]
        job_count = result["job_count"]

        record = company_health.setdefault(
            company,
            {
                "date": today,
                "today_max_jobs": 0,
                "today_last_error": None,
                "historical_max_jobs": 0,
                "consecutive_bad_days": 0,
                "alerted": False,
            },
        )

        if record["date"] != today:
            was_bad_day = record["today_max_jobs"] == 0
            has_track_record = record["historical_max_jobs"] > 0

            if was_bad_day and has_track_record:
                record["consecutive_bad_days"] += 1
            else:
                record["consecutive_bad_days"] = 0
                record["alerted"] = False

            record["date"] = today
            record["today_max_jobs"] = 0
            record["today_last_error"] = None

        record["today_max_jobs"] = max(record["today_max_jobs"], job_count)
        record["historical_max_jobs"] = max(record["historical_max_jobs"], job_count)

        record["today_last_error"] = result["error"]

        if job_count > 0:
            record["consecutive_bad_days"] = 0
            record["alerted"] = False

        if (
            record["consecutive_bad_days"] >= CONSECUTIVE_BAD_DAYS_THRESHOLD
            and not record["alerted"]
            and record["historical_max_jobs"] > 0
        ):
            record["alerted"] = True
            newly_flagged.append(
                {
                    "company": company,
                    "consecutive_bad_days": record["consecutive_bad_days"],
                    "last_error": record["today_last_error"],
                    "historical_max_jobs": record["historical_max_jobs"],
                }
            )

    return newly_flagged


def format_company_health_email(newly_flagged):
    lines = [
        f"{len(newly_flagged)} listing source(s) need attention.",
        "",
    ]

    for entry in newly_flagged:
        lines.append(entry["company"])
        lines.append(f"No jobs collected for {entry['consecutive_bad_days']} completed check day(s)")
        lines.append(f"Previously returned as many as {entry['historical_max_jobs']} jobs")

        if entry["last_error"]:
            lines.append(f"Latest fetch error: {entry['last_error']}")
        else:
            lines.append("The latest search completed with zero results.")

        lines.append("")

    return "\n".join(lines)


def group_email_jobs(new_jobs):
    """Return company groups ordered by priority, then name."""
    priority_order = {"high": 0, "medium": 1, "low": 2}
    groups = {}
    for job in new_jobs:
        groups.setdefault(job["company"], []).append(job)

    def group_key(item):
        company, jobs = item
        rank = min(priority_order.get(job.get("priority", "").strip().lower(), 99)
                   for job in jobs)
        return rank, company.casefold(), company

    return [
        (company, sorted(jobs, key=lambda job: (job["title"].casefold(), job["title"])))
        for company, jobs in sorted(groups.items(), key=group_key)
    ]


def format_email_subject(new_jobs, browser_bot=False):
    companies = [company for company, _ in group_email_jobs(new_jobs)]
    names = ", ".join(companies[:5])
    if len(companies) > 5:
        names += f" +{len(companies) - 5} more"
    count = len(new_jobs)
    noun = "internship" if count == 1 else "internships"
    subject = f"{names} — {count} new {noun}" if names else f"{count} new {noun}"
    if any(is_fpga_or_verification_job(job) for job in new_jobs):
        subject = "[FPGA / Verification] " + subject
    return subject + (" (browser bot)" if browser_bot else "")


def is_fpga_or_verification_job(job):
    keywords = (
        "fpga", "fpgas", "field programmable gate array", "rtl", "hdl", "vhdl",
        "verilog", "systemverilog", "uvm", "dft", "logic synthesis",
        "verification", "silicon validation", "digital design", "digital logic",
    )
    title = re.sub(r"[-‐‑–]", " ", job.get("title", ""))
    return any(has_keyword(title, keyword) for keyword in keywords)


def format_email_body(new_jobs, errors):
    count = len(new_jobs)
    lines = [f"{count} new {'job' if count == 1 else 'jobs'} found!", ""]
    priority_order = {"high": 0, "medium": 1, "low": 2}

    highlighted = sorted(
        (job for job in new_jobs if is_fpga_or_verification_job(job)),
        key=lambda job: (job["company"].casefold(), job["title"].casefold()),
    )
    if highlighted:
        lines.append(f"FPGA / verification — {len(highlighted)}")
        for job in highlighted:
            lines.append(f"- {job['company']} — {job['title']}")
            lines.append(f"  {job['url']}")
        lines.append("")

    for company, jobs in group_email_jobs(new_jobs):
        lines.append(company)
        priority = min((job.get("priority", "").strip().lower() for job in jobs),
                       key=lambda value: (priority_order.get(value, 99), value))
        lines.append(f"Priority: {priority.capitalize() if priority else 'Unspecified'}")
        lines.append(f"{len(jobs)} new {'role' if len(jobs) == 1 else 'roles'}")
        lines.append("")

        for job in jobs:
            lines.append(job["title"])
            if job.get("location"):
                lines.append(f"Location: {job['location']}")
            if job.get("updated_at"):
                lines.append(f"Updated: {job['updated_at']}")
            if job.get("matched_keywords"):
                lines.append(f"Matched: {', '.join(job['matched_keywords'])}")
            lines.append(job["url"])
            lines.append("")

    if errors:
        lines.append("Errors:")
        for error in errors:
            lines.append(f"- {error}")

    return "\n".join(lines)


def format_run_summary(stats, new_jobs, errors):
    lines = [
        "Run summary:",
        f"Companies checked: {stats['companies_checked']}",
        f"Total jobs fetched: {stats['total_jobs_fetched']}",
        f"Relevant internship roles found: {stats['relevant_jobs_found']}",
        f"New roles found: {len(new_jobs)}",
        f"Errors: {len(errors)}",
    ]

    return "\n".join(lines)


def send_email(subject, body):
    sender = os.environ["EMAIL_USER"]
    password = os.environ["EMAIL_PASS"]
    recipient = os.environ["EMAIL_TO"]

    message = MIMEText(body, "plain", "utf-8")
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(sender, password)
        server.send_message(message)


def send_or_print_email(subject, body):
    if DRY_RUN:
        print("")
        print("DRY_RUN is on. Email was not sent.")
        print(f"Subject: {subject}")
        print(body)
        return

    send_email(subject, body)


def restore_rate_limit_cooldowns(company_health):
    rate_limited_until.clear()
    rate_limited_until.update({
        host: until
        for host, until in company_health.get(RATE_LIMIT_STATE_KEY, {}).items()
        if until > time.time()
    })


def main():
    if TEST_EMAIL_ONLY:
        send_or_print_email(
            "Test email from internship alert bot",
            "This is a test email. Your email setup is working.",
        )
        if not DRY_RUN:
            print("Test email sent.")
        return

    companies = filter_companies_for_test(load_companies())

    seen_jobs = load_seen_jobs()
    daily_state = load_daily_state()
    today_state = get_today_state(daily_state)
    company_health = load_company_health()
    restore_rate_limit_cooldowns(company_health)

    new_jobs, errors, stats, company_results = find_new_jobs(
        companies, seen_jobs, load_workday_snapshot()
    )

    newly_flagged = update_company_health(company_health, company_results)

    if newly_flagged:
        subject = "1 company may need attention" if len(newly_flagged) == 1 else f"{len(newly_flagged)} companies may need attention"
        email_body = format_company_health_email(newly_flagged)

        print("")
        print(email_body)

        send_or_print_email(subject, email_body)

    if new_jobs:
        if not DRY_RUN:
            today_state["new_jobs_found"] += len(new_jobs)

        subject = format_email_subject(new_jobs)
        email_body = format_email_body(new_jobs, errors)
        email_body += "\n\n" + format_run_summary(stats, new_jobs, errors)

        print("")
        print(email_body)

        send_or_print_email(subject, email_body)

    else:
        print("")
        print("No new jobs found this run.")

    # A partial check cannot establish that the whole bot had a quiet day.
    pending_dates = [] if os.environ.get("TARGET_COMPANIES", "").strip() else get_pending_daily_summary_dates(daily_state)

    if pending_dates:
        subject = "No new internship roles today" if len(pending_dates) == 1 else f"No new internship roles ({len(pending_dates)} quiet days)"
        email_body = "No new internship roles were found on:\n\n"
        email_body += "\n".join(f"- {date}" for date in pending_dates)
        email_body += "\n\nYour internship alert bot ran successfully."
        email_body += "\n\n" + format_run_summary(stats, new_jobs, errors)

        if errors:
            email_body += "\n\nErrors:\n"
            for error in errors:
                email_body += f"- {error}\n"

        print("")
        print(email_body)

        send_or_print_email(subject, email_body)

        if not DRY_RUN:
            for date in pending_dates:
                daily_state[date]["daily_summary_sent"] = True

    if DRY_RUN:
        print("DRY_RUN is on. State files were not saved.")
    else:
        save_seen_jobs(seen_jobs)
        save_daily_state(daily_state)
        if rate_limited_until:
            company_health[RATE_LIMIT_STATE_KEY] = {
                host: until for host, until in rate_limited_until.items() if until > time.time()
            }
        else:
            company_health.pop(RATE_LIMIT_STATE_KEY, None)
        save_company_health(company_health)


if __name__ == "__main__":
    main()


"""
LOCAL TEST COMMANDS

Test email only:
TEST_EMAIL_ONLY=true python3 monitor.py

Test one company without saving state:
DRY_RUN=true TEST_COMPANY=zoox python3 monitor.py

Show all jobs found for one company without saving:
DRY_RUN=true DEBUG_JOBS=true TEST_COMPANY=snap python3 monitor.py

Test Intel Workday without saving:
DRY_RUN=true DEBUG_JOBS=true TEST_COMPANY=intel python3 monitor.py

Normal full run:
python3 monitor.py

After changes, commit and push:
git add monitor.py companies.csv daily_state.json seen_jobs.json requirements.txt
git commit -m "Clean up monitor script"
git push
"""