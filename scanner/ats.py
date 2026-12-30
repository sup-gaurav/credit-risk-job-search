"""Employer career-portal adapters (Section 3.2 Platform 3).

Each adapter uses the vendor's public JSON job feed. An adapter that fails, is
blocked or returns an unexpected shape is reported as a coverage gap, never as
zero vacancies.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

from .common import Budget, Http, Throttled, clean_text, iso, now_utc, parse_iso, relative_bounds, stable_id

INDIA = re.compile(
    r"\bindia\b|mumbai|navi mumbai|thane|powai|bengaluru|bangalore|\bpune\b|gurugram|gurgaon|"
    r"\bdelhi\b|\bnoida\b|\bncr\b|hyderabad|secunderabad|chennai|kolkata|ahmedabad|gandhinagar|"
    r"gift city|jaipur|kochi|coimbatore|indore|chandigarh|mohali|vadodara|nagpur|lucknow|"
    r"bhubaneswar|thiruvananthapuram|trivandrum|mysuru|mysore|surat|visakhapatnam|"
    r"maharashtra|karnataka|tamil nadu|telangana|haryana|uttar pradesh|west bengal|gujarat|rajasthan|kerala",
    re.I,
)
US_INDIANA_RX = re.compile(
    r"\b(?:indiana|indianapolis|fort wayne|evansville|south bend|carmel|fishers|bloomington|lafayette|muncie|terre haute|gary|hammond)\b",
    re.I,
)
RELEVANT = re.compile(
    r"risk|credit|model|quant|ifrs|basel|\becl\b|cecl|ccar|scorecard|analytics|data scien|impairment|capital|stress",
    re.I,
)
WORKDAY_INDIA = "c4f78be1a8f14da0ab49ce1162348a5e"


def _row(company, title, location, url, job_id, platform, **extra):
    row = {"company": company, "title": title or "", "location": location or "", "url": url, "job_id": str(job_id), "platform": platform}
    row.update({k: v for k, v in extra.items() if v not in (None, "")})
    return row


def _day_bounds(date_text: str, seen: datetime):
    """A date-only ATS field: the posting happened sometime during that UTC day."""
    dt = parse_iso(date_text[:10]) if date_text else None
    if not dt:
        return None
    latest = min(seen, dt + timedelta(hours=24))
    return dt + (latest - dt) / 2, dt, latest, "day"


# Portals whose search takes a term, so a scan can add a few more. Workday is left out: it refuses most requests already.
EXTRA_TERM_TYPES = frozenset({"oracle", "smartrecruiters", "eightfold", "phenom", "successfactors", "radancy", "avature"})


def _terms(settings, usual):
    """The adapter's usual search terms, or the extra ones when this is the second pass."""
    return settings.get("only_terms") or usual


def workday(http: Http, emp: dict, cfg: dict, terms: list[str], settings: dict, budget: Budget):
    host, site = cfg["host"], cfg["site"]
    tenant = host.split(".")[0]
    root = f"https://{host}/wday/cxs/{tenant}/{site}"
    seen_paths, rows = {}, []
    india_only = cfg.get("india_only")
    facet_ok = not india_only
    wd_terms = settings.get("workday_search_terms") or terms[:3]
    wd_pages = min(settings.get("max_pages", 2), settings.get("workday_max_pages", 1))
    wd_details = settings.get("workday_max_details", settings.get("max_details_per_employer", 6))
    wd_headers = {
        "Accept": "application/json",
        "Origin": f"https://{host}",
        "Referer": f"https://{host}/{site}",
    }
    wd_post_headers = {**wd_headers, "Content-Type": "application/json"}
    for term in wd_terms:
        for page in range(wd_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            body = {"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": term}
            if facet_ok:
                body["appliedFacets"] = {"locationCountry": [WORKDAY_INDIA]}
            resp = http.post(root + "/jobs", json=body, headers=wd_post_headers)
            if resp.status_code in (400, 422) and facet_ok:
                facet_ok = False  # this tenant names its country facet differently
                body["appliedFacets"] = {}
                resp = http.post(root + "/jobs", json=body, headers=wd_post_headers)
            if resp.status_code != 200:
                return rows, f"http_{resp.status_code}"
            data = resp.json()
            postings = data.get("jobPostings")
            if not isinstance(postings, list):
                return rows, "unexpected_response"
            def evidence(post):
                return bool(INDIA.search(post.get("locationsText") or "") or INDIA.search((post.get("externalPath") or "").replace("-", " ")))

            # Trust the country facet only when most of what came back visibly is in India;
            # some tenants ignore an unknown facet and return every country.
            facet_works = facet_ok and postings and sum(map(evidence, postings)) >= 0.6 * len(postings)
            for post in postings:
                path = post.get("externalPath") or ""
                if not path or path in seen_paths:
                    continue
                location = post.get("locationsText") or ""
                in_india = india_only or facet_works or evidence(post)
                seen_paths[path] = True
                if not in_india or not RELEVANT.search(post.get("title") or ""):
                    continue
                rows.append(
                    _row(emp["name"], post.get("title"), location if INDIA.search(location) else (location + ", India").strip(", "),
                         f"https://{host}/{site}{path}", (post.get("bulletFields") or [path.rsplit('_', 1)[-1]])[0],
                         "workday", posted_text=post.get("postedOn"), _detail=root + path)
                )
            if len(postings) < 20:
                break
    for row in rows[:wd_details]:
        if budget.spent:
            break
        try:
            info = http.get(row["_detail"], headers=wd_headers).json().get("jobPostingInfo", {})
        except Throttled:
            break
        except Exception:  # detail is an enrichment; the listing itself stands
            continue
        row["description"] = clean_text(info.get("jobDescription", ""))
        row["start_date"] = info.get("startDate")
        if info.get("externalUrl"):
            row["url"] = info["externalUrl"]
        if info.get("location") and INDIA.search(info["location"]):
            row["location"] = info["location"]
    for row in rows:
        row.pop("_detail", None)
    return rows, "ok"


def greenhouse(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    resp = http.get(f"https://boards-api.greenhouse.io/v1/boards/{cfg['board']}/jobs", params={"content": "true"})
    if resp.status_code != 200:
        return [], f"http_{resp.status_code}"
    rows = []
    for job in resp.json().get("jobs", []):
        location = (job.get("location") or {}).get("name", "")
        offices = " ".join(o.get("name", "") + " " + (o.get("location") or "") for o in job.get("offices") or [])
        if not RELEVANT.search(job.get("title", "")) or not INDIA.search(location + " " + offices):
            continue
        rows.append(
            _row(emp["name"], job.get("title"), location, job.get("absolute_url"), job.get("id"), "greenhouse",
                 description=clean_text(clean_text(job.get("content", ""))),
                 posted_iso=job.get("first_published"), updated_iso=job.get("updated_at"))
        )
    return rows, "ok"


def lever(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    resp = http.get(f"https://api.lever.co/v0/postings/{cfg['company']}", params={"mode": "json"})
    if resp.status_code != 200:
        return [], f"http_{resp.status_code}"
    rows = []
    for job in resp.json():
        cats = job.get("categories") or {}
        location = cats.get("location") or ""
        every = " ".join(cats.get("allLocations") or []) + " " + location
        in_india = (job.get("country") or "").strip().upper() == "IN" or bool(INDIA.search(every))
        if not RELEVANT.search(job.get("text", "")) or not in_india:
            continue
        created = job.get("createdAt")
        rows.append(
            _row(emp["name"], job.get("text"), location, job.get("hostedUrl"), job.get("id"), "lever",
                 description=clean_text((job.get("descriptionPlain") or "") + "\n" + (job.get("additionalPlain") or "")
                                        + "\n" + " ".join(clean_text(l.get("content", "")) for l in job.get("lists") or [])),
                 posted_iso=iso(datetime.fromtimestamp(created / 1000, timezone.utc)) if created else None,
                 apply_url=job.get("applyUrl"))
        )
    return rows, "ok"


def smartrecruiters(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    rows, seen = [], set()
    for term in _terms(settings, terms[:3]):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(f"https://api.smartrecruiters.com/v1/companies/{cfg['company']}/postings",
                        params={"country": "in", "q": term, "limit": 100})
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        for job in resp.json().get("content", []):
            if job.get("id") in seen or not RELEVANT.search(job.get("name", "")):
                continue
            seen.add(job.get("id"))
            loc = job.get("location") or {}
            place = ", ".join(x for x in [loc.get("city"), loc.get("region"), "India"] if x)
            rows.append(_row(emp["name"], job.get("name"), place + (" (Remote)" if loc.get("remote") else ""),
                             f"https://jobs.smartrecruiters.com/{cfg['company']}/{job.get('id')}", job.get("id"),
                             "smartrecruiters", posted_iso=job.get("releasedDate")))
    return rows, "ok"


def oracle(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host, site = cfg["host"].rstrip("/"), cfg["site"]
    rows, seen = [], set()
    for term in _terms(settings, terms):
        if budget.spent:
            return rows, "budget_exhausted"
        finder = f'findReqs;siteNumber={site},facetsList=LOCATIONS;POSTING_DATES,limit=25,keyword="{term}",sortBy=POSTING_DATES_DESC'
        if cfg.get("location_id"):
            finder += f",locationId={cfg['location_id']}"
        resp = http.get(f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
                        params={"onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": finder})
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        items = resp.json().get("items") or []
        for req in (items[0].get("requisitionList") if items else []) or []:
            rid = str(req.get("Id"))
            location = req.get("PrimaryLocation") or ""
            country = req.get("PrimaryLocationCountry") or ""
            in_india = cfg.get("india_only") or cfg.get("location_id") or country == "IN" or INDIA.search(location)
            if rid in seen or not in_india or not RELEVANT.search(req.get("Title", "")):
                continue
            seen.add(rid)
            rows.append(_row(emp["name"], req.get("Title"), location or "India",
                             f"{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}", rid, "oracle",
                             posted_date=req.get("PostedDate"), description=clean_text(req.get("ShortDescriptionStr") or "")))
    return rows, "ok"


def ashby(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    resp = http.get(f"https://api.ashbyhq.com/posting-api/job-board/{cfg['board']}", headers={"Accept": "application/json"})
    if resp.status_code != 200:
        return [], f"http_{resp.status_code}"
    rows = []
    for job in resp.json().get("jobs", []):
        if not RELEVANT.search(job.get("title") or ""):
            continue
        location = job.get("location") or ""
        secondary = " ".join((s.get("location") or "") for s in (job.get("secondaryLocations") or []))
        addr = ((job.get("address") or {}).get("postalAddress") or {})
        country = str(addr.get("addressCountry") or "").strip().upper()
        addr_text = " ".join(str(addr.get(k) or "") for k in ("addressLocality", "addressRegion", "addressCountry"))
        every = f"{location} {secondary} {addr_text}"
        if country not in ("IN", "INDIA") and not INDIA.search(every):
            continue
        rows.append(
            _row(
                emp["name"], job.get("title"), location or "India",
                job.get("jobUrl") or job.get("applyUrl"), job.get("id"), "ashby",
                description=clean_text(job.get("descriptionPlain") or job.get("descriptionHtml") or ""),
                posted_iso=job.get("publishedAt"),
                apply_url=job.get("applyUrl"),
            )
        )
    return rows, "ok"


def eightfold(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    domain = cfg["domain"].strip()
    is_v2 = cfg.get("api_version") == "v2"
    rows, seen = [], set()
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        api_path = "/api/apply/v2/jobs" if is_v2 else "/api/pcsx/search"
        resp = http.get(
            f"https://{host}{api_path}",
            params={"domain": domain, "location": "India", "query": term, "start": 0, "num": 20},
            headers={"Accept": "application/json"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        body = resp.json() or {}
        positions = body.get("positions") if is_v2 else (body.get("data") or {}).get("positions")
        if not isinstance(positions, list):
            return rows, "unexpected_response"
        for pos in positions:
            jid = str(pos.get("id") or pos.get("displayJobId") or "")
            if not jid or jid in seen:
                continue
            title = (pos.get("name") or "").strip()
            locs = pos.get("locations") or ([pos.get("location")] if pos.get("location") else [])
            loc_text = ", ".join(str(x) for x in locs if x)
            if not RELEVANT.search(title) or not INDIA.search(loc_text):
                continue
            seen.add(jid)
            ts = pos.get("postedTs") or pos.get("creationTs") or pos.get("t_create") or pos.get("t_update")
            posted_iso = None
            if ts is not None:
                try:
                    posted_iso = iso(datetime.fromtimestamp(int(ts), timezone.utc))
                except (TypeError, ValueError, OSError):
                    posted_iso = None
            pos_url = (pos.get("canonicalPositionUrl") or pos.get("positionUrl") or "").strip()
            if pos_url.startswith("/"):
                url = f"https://{host}{pos_url}"
            elif pos_url.startswith("http"):
                url = pos_url
            else:
                url = f"https://{host}/careers"
            desc = clean_text(pos.get("job_description") or "") if is_v2 else ""
            rows.append(_row(emp["name"], title, locs[0] if locs else "India", url, jid, "eightfold", posted_iso=posted_iso, description=desc or None))
    return rows, "ok"


def phenom(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    path = cfg["path"].strip()
    base_locale = path.rsplit("/search-results", 1)[0]
    rows, seen = [], set()
    ddo_rx = re.compile(r"phApp\.ddo\s*=\s*(\{.*?\});\s*(?:phApp\.|</script>)", re.S)
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}{path}",
            params={"keywords": term, "selected_fields": '{"country":["India"]}'},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        m = ddo_rx.search(resp.text or "")
        if not m:
            return rows, "unexpected_response"
        ddo = json.loads(m.group(1))
        jobs = ((ddo.get("eagerLoadRefineSearch") or {}).get("data") or {}).get("jobs") or []
        if not isinstance(jobs, list):
            return rows, "unexpected_response"
        for job in jobs:
            seq = (job.get("jobSeqNo") or "").strip()
            jid = str(job.get("jobId") or job.get("reqId") or seq or "")
            if not jid or jid in seen:
                continue
            title = (job.get("title") or "").replace("\u200b", "").strip()
            loc = job.get("location") or ", ".join(x for x in (job.get("city"), job.get("state"), job.get("country")) if x)
            in_india = "india" in (job.get("country") or "").lower() or bool(INDIA.search(loc))
            if not in_india or not RELEVANT.search(title):
                continue
            seen.add(jid)
            apply_url = html.unescape(job.get("applyUrl") or "").strip()
            if not apply_url.startswith("http"):
                apply_url = ""
            url = f"https://{host}{base_locale}/job/{seq}" if seq else (apply_url or f"https://{host}{path}")
            posted_raw = (job.get("postedDate") or "").strip()
            posted_date = posted_raw[:10] if posted_raw else None
            posted_iso = None
            if not posted_date and job.get("dateCreated"):
                dt = parse_iso(job.get("dateCreated"))
                posted_iso = iso(dt) if dt else None
            desc = clean_text(job.get("descriptionTeaser") or "")
            rows.append(
                _row(
                    emp["name"], title, loc or "India", url, jid, "phenom",
                    posted_date=posted_date, posted_iso=posted_iso, description=desc,
                    apply_url=apply_url or None,
                )
            )
    return rows, "ok"


def successfactors(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    rows, seen = [], set()
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}/services/rss/job/",
            params={"keywords": f"({term}) AND locationSearch:(India)"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        root = ET.fromstring(resp.text)
        for it in root.findall(".//item"):
            raw_title = (it.findtext("title") or "").strip()
            if not raw_title or "no jobs currently available" in raw_title.lower():
                continue
            m_loc = re.search(r"\(([^()]+)\)\s*$", raw_title)
            if m_loc:
                loc = m_loc.group(1).strip()
                title = raw_title[:m_loc.start()].strip()
            else:
                loc, title = "", raw_title
            if US_INDIANA_RX.search(raw_title):
                continue
            in_india = bool(INDIA.search(loc)) or bool(re.search(r"(?:^|,\s*)IN(?:\s*,|\s*$|\s+\d)", loc))
            if not in_india or not RELEVANT.search(title):
                continue
            link = (it.findtext("link") or "").strip().split("?")[0]
            if not link:
                continue
            m_id = re.search(r"/(\d+)/?$", link)
            jid = m_id.group(1) if m_id else stable_id(link)
            if jid in seen:
                continue
            seen.add(jid)
            pub_raw = (it.findtext("pubDate") or "").strip()
            posted_iso = None
            if pub_raw:
                try:
                    dt = parsedate_to_datetime(pub_raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    posted_iso = iso(dt)
                except (TypeError, ValueError):
                    posted_iso = None
            desc = clean_text(it.findtext("description") or "")
            rows.append(
                _row(emp["name"], title, loc or "India", link, jid, "successfactors", posted_iso=posted_iso, description=desc)
            )
    return rows, "ok"


def goldman(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    rows, seen = [], set()
    query = (
        "query GetRoles($searchQueryInput: RoleSearchQueryInput!) { "
        "roleSearch(searchQueryInput: $searchQueryInput) { "
        "totalCount items { roleId externalSource { sourceId } jobTitle corporateTitle division "
        "locations { city state country } shortDescription descriptionHtml lastPostedDate createdDate } } }"
    )
    for term in ("credit risk", "risk"):
        if budget.spent:
            return rows, "budget_exhausted"
        body = {
            "operationName": "GetRoles",
            "variables": {
                "searchQueryInput": {
                    "page": {"pageSize": 25, "pageNumber": 0},
                    "sort": {"sortStrategy": "POSTED_DATE", "sortOrder": "DESC"},
                    "filters": [{"filterCategoryType": "LOCATION", "filters": [{"filter": "India"}]}],
                    "experiences": ["PROFESSIONAL"],
                    "searchTerm": term,
                }
            },
            "query": query,
        }
        resp = http.post("https://api-higher.gs.com/gateway/api/v1/graphql", json=body, headers={"Accept": "application/json", "Content-Type": "application/json"})
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        items = (((resp.json() or {}).get("data") or {}).get("roleSearch") or {}).get("items")
        if not isinstance(items, list):
            return rows, "unexpected_response"
        for item in items:
            sid = str(((item.get("externalSource") or {}).get("sourceId")) or item.get("roleId") or "")
            if not sid or sid in seen:
                continue
            title = (item.get("jobTitle") or "").strip()
            locs = [", ".join(x for x in (l.get("city"), l.get("state"), l.get("country")) if x) for l in (item.get("locations") or [])]
            loc_text = " ; ".join(locs) or "India"
            if not INDIA.search(loc_text) or not RELEVANT.search(f"{title} {item.get('division') or ''}"):
                continue
            seen.add(sid)
            posted_raw = (item.get("lastPostedDate") or item.get("createdDate") or "").strip()
            posted_date = posted_raw[:10] if posted_raw else None
            desc = clean_text(item.get("descriptionHtml") or item.get("shortDescription") or "")
            rows.append(
                _row(emp["name"], title, locs[0] if locs else "India", f"https://higher.gs.com/roles/{sid}", sid, "goldman",
                     posted_date=posted_date, description=desc)
            )
    return rows, "ok"


def _parse_radancy_date(text: str, seen: datetime) -> str | None:
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", s)
    if m:
        mm, dd, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{yy:04d}-{mm:02d}-{dd:02d}"
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})(?:\s+(\d{4}))?\b", s)
    if m:
        dd, mon, yy = int(m.group(1)), m.group(2)[:3].title(), m.group(3)
        try:
            year = int(yy) if yy else seen.year
            dt = datetime.strptime(f"{dd} {mon} {year}", "%d %b %Y").date()
            if not yy and dt > seen.date() + timedelta(days=2):
                dt = datetime.strptime(f"{dd} {mon} {year - 1}", "%d %b %Y").date()
            return dt.isoformat()
        except ValueError:
            pass
    m = re.search(r"\b([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})\b", s)
    if m:
        mon, dd, yy = m.group(1)[:3].title(), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime.strptime(f"{dd} {mon} {yy}", "%d %b %Y").date()
            return dt.isoformat()
        except ValueError:
            pass
    return None


def radancy(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    rows, seen = [], set()
    now = now_utc()
    headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/html"}
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}/search-jobs/results",
            params={
                "ActiveFacetID": "1269750",
                "CurrentPage": "1",
                "RecordsPerPage": "25",
                "Keywords": term,
                "SearchResultsModuleName": "Search Results",
                "FacetFilters[0].ID": "1269750",
                "FacetFilters[0].FacetType": "2",
                "FacetFilters[0].IsApplied": "true",
            },
            headers=headers,
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        html_s = resp.text or ""
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                html_s = payload.get("results") or ""
        except Exception:
            pass
        soup = BeautifulSoup(html_s, "html.parser")
        for a in soup.select("a[data-job-id]"):
            jid = (a.get("data-job-id") or "").strip()
            if not jid or jid in seen:
                continue
            li = a.find_parent("li") or a.parent
            loc_el = a.select_one("[class*=location]") or (li.select_one("[class*=location]") if li else None)
            raw_loc = loc_el.get_text(" ", strip=True) if loc_el else ""
            loc = re.sub(r"^location:\s*", "", raw_loc, flags=re.I).strip()
            dt_el = a.select_one("[class*=date]") or (li.select_one("[class*=date]") if li else None)
            raw_dt = dt_el.get_text(" ", strip=True) if dt_el else ""
            posted_date = _parse_radancy_date(raw_dt, now)

            h = a.select_one("h2, h3") or (li.select_one("h2, h3") if li else None)
            if h:
                title = h.get_text(" ", strip=True)
            else:
                title = a.get_text(" ", strip=True)
                if raw_loc:
                    title = title.replace(raw_loc, " ")
                if loc:
                    title = title.replace(loc, " ")
                if raw_dt:
                    title = title.replace(raw_dt, " ")
                title = re.sub(r"\s+", " ", title).strip()
            title = re.sub(r"^view\s+(?:job|role)\s+", "", title, flags=re.I).strip()
            if not title or title.lower() in ("view job", "view role", "apply", "apply now"):
                continue

            href = (a.get("href") or "").strip()
            if href.startswith("/"):
                url = f"https://{host}{href}"
            elif href.startswith("http"):
                url = href
            else:
                continue

            if US_INDIANA_RX.search(loc):
                continue
            in_india = bool(INDIA.search(loc) or INDIA.search(href.replace("-", " ").replace("/", " ")))
            if not in_india or not RELEVANT.search(title):
                continue

            seen.add(jid)
            rows.append(_row(emp["name"], title, loc or "India", url, jid, "radancy", posted_date=posted_date))
    return rows, "ok"


def avature(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    path = cfg["path"].strip().rstrip("/")
    india_only = bool(cfg.get("india_only"))
    search_terms = _terms(settings, ("credit risk", "risk"))
    if not india_only:
        search_terms = [f"{term} India" for term in search_terms]
    rows, seen = [], set()
    for term in search_terms:
        if budget.spent:
            return rows, "budget_exhausted"
        quoted = quote(term)
        resp = http.get(f"https://{host}{path}/{quoted}", params={"jobRecordsPerPage": "20"})
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        soup = BeautifulSoup(resp.text or "", "html.parser")
        for art in soup.select("article.article--result"):
            a = next(
                (
                    x for x in art.select("a[href*='JobDetail'], a[href*='FolderDetail']")
                    if x.get_text(strip=True) and x.get_text(" ", strip=True).lower() not in ("learn more", "apply", "apply now", "view job", "view role")
                ),
                None,
            )
            if not a:
                continue
            title = a.get_text(" ", strip=True)
            href = (a.get("href") or "").strip()
            if href.startswith("/"):
                href = f"https://{host}{href}"
            if not href.startswith("http"):
                continue
            m_id = re.search(r"/(\d+)/?$", href.split("?")[0])
            jid = m_id.group(1) if m_id else stable_id(href)
            if jid in seen:
                continue
            art_text = art.get_text(" | ", strip=True)
            in_india = india_only or (bool(INDIA.search(art_text)) and not US_INDIANA_RX.search(art_text))
            if not in_india or not RELEVANT.search(title):
                continue
            sub_el = art.select_one(".article__header__text__subtitle, [class*=location], .list-item-location")
            sub_txt = sub_el.get_text(" ", strip=True) if sub_el else ""
            parts = [p.strip() for p in re.split(r"\s*\|\s*", sub_txt) if p.strip()]
            city_parts = [p for p in parts if INDIA.search(p) and not re.search(r"offices|private limited|\bltd\b|\bllp\b", p, re.I)]
            if city_parts:
                loc = city_parts[-1]
            elif india_only:
                loc = "India"
            else:
                m_loc = INDIA.search(art_text)
                loc = m_loc.group(0) if m_loc else "India"
            seen.add(jid)
            rows.append(_row(emp["name"], title, loc, href, jid, "avature"))
    return rows, "ok"


def beesite(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    country_id = cfg.get("country_id", 81)
    detail_base = cfg.get("detail_base", "https://careers.db.com/professionals/search-roles/#/professional/job/")
    rows, seen = [], set()
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        payload = {
            "LanguageCode": "en",
            "SearchParameters": {
                "FirstItem": 1,
                "CountItem": 30,
                "Sort": [{"Criterion": "PublicationStartDate", "Direction": "DESC"}],
                "MatchedObjectDescriptor": [
                    "PositionID", "PositionTitle", "PositionLocation.CountryName",
                    "PositionLocation.CityName", "PublicationStartDate", "PositionURI",
                ],
            },
            "SearchCriteria": [
                {"CriterionName": "PositionLocation.Country", "CriterionValue": [country_id]},
                {"CriterionName": "Keyword", "CriterionValue": [term]},
            ],
        }
        resp = http.get(f"https://{host}/search/", params={"data": json.dumps(payload)})
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        items = ((resp.json() or {}).get("SearchResult") or {}).get("SearchResultItems") or []
        for item in items:
            d = item.get("MatchedObjectDescriptor") or {}
            jid = str(d.get("PositionID") or "")
            if not jid or jid in seen:
                continue
            title = html.unescape(d.get("PositionTitle") or "").strip()
            if not RELEVANT.search(title):
                continue
            locs = d.get("PositionLocation") or []
            cities = [str(l.get("CityName")).strip() for l in locs if isinstance(l, dict) and l.get("CityName")]
            loc = ", ".join(cities + ["India"]) if cities else "India"
            url = f"{detail_base}{jid}"
            posted_date = (d.get("PublicationStartDate") or "")[:10] or None
            seen.add(jid)
            rows.append(_row(emp["name"], title, loc, url, jid, "beesite", posted_date=posted_date))
    return rows, "ok"


def bofa(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg.get("host", "careers.bankofamerica.com").strip().rstrip("/")
    now = now_utc()
    resp = http.get(
        f"https://{host}/services/jobssearchservlet",
        params={"start": 0, "rows": 200, "search": "jobsByCountry", "country": "India"},
        headers={"Accept": "application/json"},
    )
    if resp.status_code != 200:
        return [], f"http_{resp.status_code}"
    rows, seen = [], set()
    for item in (resp.json() or {}).get("jobsList") or []:
        jid = str(item.get("jobRequisitionId") or "").strip()
        if not jid or jid in seen:
            continue
        title = (item.get("postingTitle") or "").strip()
        loc = (item.get("location") or "").strip()
        if not INDIA.search(loc) or not RELEVANT.search(title):
            continue
        jcr = (item.get("jcrURL") or "").strip()
        url = f"https://{host}{jcr}" if jcr.startswith("/") else jcr
        if not url.startswith("http"):
            continue
        posted_date = _parse_radancy_date(item.get("postedDate") or "", now)
        seen.add(jid)
        rows.append(_row(emp["name"], title, loc or "India", url, jid, "bofa", posted_date=posted_date))
    return rows, "ok"


def wellsfargo(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg.get("host", "www.wellsfargojobs.com").strip().rstrip("/")
    rows, seen = [], set()
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(f"https://{host}/en/jobs/", params={"search": term, "country": "India"})
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        soup = BeautifulSoup(resp.text or "", "html.parser")
        for card in soup.select(".card-job"):
            a = card.select_one("h2.card-title a[href], a.stretched-link[href], a[href*='/en/jobs/']")
            if not a:
                continue
            title = a.get_text(" ", strip=True)
            href = (a.get("href") or "").strip()
            url = f"https://{host}{href}" if href.startswith("/") else href
            if not url.startswith("http"):
                continue
            id_el = card.select_one("[data-id]")
            if id_el and id_el.get("data-id"):
                jid = str(id_el["data-id"]).strip()
            else:
                m_id = re.search(r"/en/jobs/([^/]+)/", href)
                jid = m_id.group(1) if m_id else stable_id(url)
            if not jid or jid in seen:
                continue
            card_text = card.get_text(" | ", strip=True)
            if US_INDIANA_RX.search(card_text) or not INDIA.search(card_text) or not RELEVANT.search(title):
                continue
            parts = [p.strip() for p in card_text.split("|") if p.strip()]
            loc = next((p for p in parts if INDIA.search(p) and p != title), "India")
            seen.add(jid)
            rows.append(_row(emp["name"], title, loc, url, jid, "wellsfargo"))
    return rows, "ok"


def amazon(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg.get("host", "www.amazon.jobs").strip().rstrip("/")
    now = now_utc()
    rows, seen = [], set()
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}/en/search.json",
            params={"base_query": term, "country": "IND", "result_limit": 25, "sort": "recent"},
            headers={"Accept": "application/json", "Accept-Encoding": "gzip, deflate"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        for item in (resp.json() or {}).get("jobs") or []:
            jid = str(item.get("id_icims") or item.get("id") or "").strip()
            if not jid or jid in seen:
                continue
            title = (item.get("title") or "").strip()
            loc = (item.get("normalized_location") or item.get("location") or "India").strip()
            in_india = (item.get("country_code") or "").upper() == "IND" or bool(INDIA.search(loc))
            if not in_india or not RELEVANT.search(title):
                continue
            jpath = (item.get("job_path") or "").strip()
            url = f"https://{host}{jpath}" if jpath.startswith("/") else jpath
            if not url.startswith("http"):
                continue
            posted_date = _parse_radancy_date(item.get("posted_date") or "", now)
            desc = clean_text((item.get("description") or item.get("description_short") or "") + "\n" + (item.get("basic_qualifications") or ""))
            seen.add(jid)
            rows.append(_row(emp["name"], title, loc, url, jid, "amazon", posted_date=posted_date, description=desc or None))
    return rows, "ok"


def atlassian(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    resp = http.get("https://www.atlassian.com/company/careers/all-jobs")
    if resp.status_code != 200:
        return [], f"http_{resp.status_code}"
    m = re.search(r'"data":\{"type":"json","value":(\[\{.*?\}\])\}', resp.text or "")
    if not m:
        return [], "unexpected_response"
    arr = json.loads(m.group(1))
    rows, seen = [], set()
    for item in arr:
        f = item.get("fields") or {}
        jid = str(f.get("id") or "").strip()
        if not jid or jid in seen:
            continue
        title = (f.get("title") or "").strip()
        locs = f.get("locations") or []
        loc_text = ", ".join(str(x) for x in locs if x)
        if not INDIA.search(loc_text) or not RELEVANT.search(title):
            continue
        url = (f.get("applyUrl") or "").strip() or f"https://www.atlassian.com/company/careers/details/{jid}"
        seen.add(jid)
        rows.append(_row(emp["name"], title, loc_text, url, jid, "atlassian"))
    return rows, "ok"


ADAPTERS = {
    "workday": workday,
    "greenhouse": greenhouse,
    "lever": lever,
    "smartrecruiters": smartrecruiters,
    "oracle": oracle,
    "ashby": ashby,
    "eightfold": eightfold,
    "phenom": phenom,
    "radancy": radancy,
    "avature": avature,
    "beesite": beesite,
    "bofa": bofa,
    "wellsfargo": wellsfargo,
    "amazon": amazon,
    "atlassian": atlassian,
    "successfactors": successfactors,
    "goldman": goldman,
}


def posted_from_row(row: dict, seen: datetime):
    """Best ATS posting estimate -> (posted_at, earliest, latest, precision) or None."""
    stamp = parse_iso(row.get("posted_iso"))
    if stamp:
        return stamp, stamp, stamp, "hour"
    if row.get("posted_date"):
        return _day_bounds(row["posted_date"], seen)
    bounds = relative_bounds(row.get("posted_text", ""))
    if bounds:
        low, high, precision = bounds
        mid = (low + high) / 2
        return seen - timedelta(hours=mid), seen - timedelta(hours=high), seen - timedelta(hours=low), precision
    if row.get("start_date"):
        return _day_bounds(row["start_date"], seen)
    stamp = parse_iso(row.get("updated_iso"))
    if stamp:
        return stamp, None, stamp, "updated"
    return None


def scan_employer(http: Http, emp: dict, terms: list[str], settings: dict, budget: Budget):
    cfg = emp.get("ats") or {}
    if cfg.get("type") == "public_listings":
        from .public_listings import scan
        return scan(http, emp, settings, budget)
    adapter = ADAPTERS.get(cfg.get("type"))
    if not adapter:
        return [], {"state": "no_adapter"}
    started = now_utc()
    try:
        rows, state = adapter(http, emp, cfg, terms, settings, budget)
    except Throttled as exc:
        state = "blocked" if getattr(exc, "challenge", False) else "throttled"
        return [], {"state": state, "error": str(exc)[:160], "challenge": bool(getattr(exc, "challenge", False))}
    except Exception as exc:  # network, JSON shape, throttling: all are gaps
        return [], {"state": "error", "error": f"{type(exc).__name__}: {exc}"[:160]}
    return rows, {"state": state, "returned": len(rows), "seconds": round((now_utc() - started).total_seconds(), 1)}
