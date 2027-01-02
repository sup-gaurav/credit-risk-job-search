"""Roles from the owner's job alert emails across LinkedIn, Naukri, and other job boards.

tools/job_alerts/Code.gs runs in the owner's Google account, reads only job alert emails and writes the job
rows (never the email) to inbox/alerts.json. The file is public input, so every field is checked before use.
"""
from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlparse

from .common import CONFIG, age_hours, iso, load_json, parse_iso

ALERTS = CONFIG.parent / "inbox" / "alerts.json"
WEEK_HOURS = 168
STALE_HOURS = 36  # the script writes at least once a day, so a longer silence means it has stopped
ALERT_PLATFORMS = frozenset({
    "linkedin", "naukri", "iimjobs", "hirist", "indeed", "efinancialcareers", "glassdoor", "foundit",
})
_NUMERIC_ID_PLATFORMS = frozenset({"linkedin", "naukri"})
_NAUKRI_URL = re.compile(r"https://www\.naukri\.com/[\w/.-]*\d{6,}$")
_ALLOWED_DOMAINS = {
    "linkedin": ("linkedin.com",),
    "naukri": ("naukri.com",),
    "iimjobs": ("iimjobs.com",),
    "hirist": ("hirist.tech", "hirist.com"),
    "indeed": ("indeed.com", "in.indeed.com"),
    "efinancialcareers": ("efinancialcareers.com", "efinancialcareers.in", "efinancialcareers.co.uk"),
    "glassdoor": ("glassdoor.com", "glassdoor.co.in"),
    "foundit": ("foundit.in", "monsterindia.com"),
}


def _text(value, limit=200):
    return re.sub(r"\s+", " ", value).strip()[:limit] if isinstance(value, str) else ""


def _valid_platform_url(platform: str, url: str) -> bool:
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == d or host.endswith("." + d) for d in _ALLOWED_DOMAINS.get(platform, ()))


def _row(raw, now, hours):
    if not isinstance(raw, dict):
        return None
    platform, job_id = raw.get("platform"), str(raw.get("job_id") or "")
    title, company, received = _text(raw.get("title")), _text(raw.get("company")), parse_iso(raw.get("received"))
    if platform not in ALERT_PLATFORMS or not title or not company or not received:
        return None
    if platform in _NUMERIC_ID_PLATFORMS:
        if not re.fullmatch(r"\d{6,20}", job_id):
            return None
    elif not re.fullmatch(r"[A-Za-z0-9_-]{4,40}", job_id):
        return None
    if received > now + timedelta(hours=1) or age_hours(received, now) > hours:
        return None
    if platform == "linkedin":
        url = f"https://www.linkedin.com/jobs/view/{job_id}"
    elif platform == "naukri":
        url = raw.get("url") if isinstance(raw.get("url"), str) and _NAUKRI_URL.match(raw["url"]) else f"https://www.naukri.com/job-listings-{job_id}"
    else:
        raw_url = raw.get("url") or ""
        if not _valid_platform_url(platform, raw_url):
            return None
        url = raw_url
    years = raw.get("years")
    if not (isinstance(years, list) and len(years) == 2 and all(isinstance(y, int) and 0 <= y <= 40 for y in years)):
        years = None
    # The posting date is not in the email. The role was open when the alert arrived, which is what the date records.
    return {"platform": platform, "job_id": job_id, "title": title, "company": company, "location": _text(raw.get("location")),
            "url": url, "posted_text": "in a job alert email", "years": years, "estimate": (received, None, received, "alert")}


def count_naukri(archive, rows, status, now):
    """Keep a week's tally of Naukri alert roles. The inbox file holds about three days, too short to judge the alerts by."""
    if status["state"] == "not_set_up":
        return
    log = archive.setdefault("naukri_alerts", {"since": iso(now), "seen": {}})
    log["seen"].update({r["job_id"]: iso(r["estimate"][0]) for r in rows if r["platform"] == "naukri"})
    log["seen"] = {k: v for k, v in log["seen"].items() if age_hours(parse_iso(v), now) <= WEEK_HOURS}
    status.update(naukri_7d=len(log["seen"]), naukri_since=log["since"])


def read(now, hours):
    """Return (rows, status). A missing or silent feed is a gap, not zero vacancies."""
    data = load_json(ALERTS)
    if not isinstance(data, dict):
        return [], {"state": "unreadable" if ALERTS.exists() else "not_set_up", "returned": 0}
    updated = parse_iso(data.get("updated"))
    found = {}
    for raw in data.get("rows") or []:
        row = _row(raw, now, hours)
        if row:
            found[(row["platform"], row["job_id"])] = row
    rows = list(found.values())
    by_platform = {}
    for r in rows:
        by_platform[r["platform"]] = by_platform.get(r["platform"], 0) + 1
    silent = updated is None or age_hours(updated, now) > STALE_HOURS
    return rows, {
        "state": "stale" if silent else "ok",
        "returned": len(rows),
        "updated": iso(updated),
        "linkedin": by_platform.get("linkedin", 0),
        "naukri": by_platform.get("naukri", 0),
        "by_platform": by_platform,
        "unparsed": data.get("unparsed") if isinstance(data.get("unparsed"), int) else None,
    }
