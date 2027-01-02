"""Optional Adzuna India API integration (zero scraping, free developer key via GitHub Secrets)."""
from __future__ import annotations

import os
from datetime import timedelta

from .common import Budget, Http, clean_text, iso, now_utc, parse_iso

DEFAULT_TERMS = ("credit risk", "model risk", "model validation", "IFRS 9", "stress testing")


def scan(http: Http, terms=None, budget: Budget | None = None):
    """Return (rows, status). Cleanly returns not_configured when secrets are absent."""
    app_id = os.environ.get("ADZUNA_APP_ID", "").strip()
    app_key = os.environ.get("ADZUNA_APP_KEY", "").strip()
    if not app_id or not app_key:
        return [], {"state": "not_configured", "returned": 0}
    rows, seen = [], set()
    now = now_utc()
    queries = tuple(terms or DEFAULT_TERMS)[:6]
    try:
        for term in queries:
            if budget and budget.spent:
                return rows, {"state": "budget_exhausted", "returned": len(rows)}
            resp = http.get(
                "https://api.adzuna.com/v1/api/jobs/in/search/1",
                params={
                    "app_id": app_id,
                    "app_key": app_key,
                    "what": term,
                    "results_per_page": 25,
                    "max_days_old": 3,
                    "sort_by": "date",
                    "content-type": "application/json",
                },
                headers={"Accept": "application/json"},
            )
            if resp.status_code != 200:
                return rows, {"state": f"http_{resp.status_code}", "returned": len(rows)}
            for item in (resp.json() or {}).get("results") or []:
                jid = str(item.get("id") or "").strip()
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                title = clean_text(item.get("title") or "")
                company = clean_text(((item.get("company") or {}).get("display_name")) or "")
                location = clean_text(((item.get("location") or {}).get("display_name")) or "India")
                url = (item.get("redirect_url") or "").strip()
                if not title or not company or not url.startswith("http"):
                    continue
                created = parse_iso(item.get("created"))
                estimate = (created, created, created, "hour") if created else (now, now - timedelta(hours=72), now, "coarse")
                rows.append({
                    "platform": "adzuna",
                    "job_id": jid,
                    "title": title,
                    "company": company,
                    "location": location or "India",
                    "url": url,
                    "description": clean_text(item.get("description") or "") or None,
                    "posted_text": item.get("created") or "via Adzuna",
                    "posted_iso": iso(created) if created else None,
                    "estimate": estimate,
                })
    except Exception as exc:
        return rows, {"state": "error", "error": f"{type(exc).__name__}: {exc}"[:160], "returned": len(rows)}
    return rows, {"state": "ok", "returned": len(rows)}
