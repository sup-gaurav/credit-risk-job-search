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
    r"risk|credit|model|quant|ifrs|basel|\becl\b|cecl|ccar|scorecard|analytics|data scien|impairment|capital|stress|"
    r"validation|\bmrm\b|icaap|\brwa\b|\birb\b|\bpd\b|\blgd\b|\bead\b|\bcva\b|\bxva\b|\bpfe\b|underwrit|portfolio|"
    r"decision scien|forecast|early warning|\bews\b|\bewi\b|\brcsa\b|governance|provisioning|collections?|recovery|"
    r"back.?test|sr ?11|regulatory|rating|lending|bureau|\bloss\b",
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
EXTRA_TERM_TYPES = frozenset({
    "oracle", "smartrecruiters", "eightfold", "phenom", "successfactors",
    "radancy", "avature", "goldman", "beesite", "wellsfargo", "amazon", "icims", "workable",
})


def _max_pages(settings, default=3):
    return max(1, min(4, int(settings.get("max_pages", default) or default)))


def _sanitize_xml(xml_text: str) -> str:
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml_text or "")
    return re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", cleaned)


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
    max_pages = _max_pages(settings, 3)
    for term in _terms(settings, terms):
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            finder = (
                f'findReqs;siteNumber={site},facetsList=LOCATIONS;POSTING_DATES,'
                f'limit=25,offset={page * 25},keyword="{term}",sortBy=POSTING_DATES_DESC'
            )
            if cfg.get("location_id"):
                finder += f",locationId={cfg['location_id']}"
            resp = http.get(f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
                            params={"onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": finder})
            if resp.status_code != 200:
                return rows, f"http_{resp.status_code}"
            items = resp.json().get("items") or []
            reqs = (items[0].get("requisitionList") if items else []) or []
            for req in reqs:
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
            if len(reqs) < 25:
                break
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
    max_pages = _max_pages(settings, 3)
    for term in _terms(settings, terms[:4]):
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            api_path = "/api/apply/v2/jobs" if is_v2 else "/api/pcsx/search"
            resp = http.get(
                f"https://{host}{api_path}",
                params={"domain": domain, "location": "India", "query": term, "start": page * 20, "num": 20},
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
            if len(positions) < 20:
                break
    return rows, "ok"


def phenom(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    path = cfg["path"].strip()
    base_locale = path.rsplit("/search-results", 1)[0]
    rows, seen = [], set()
    ddo_rx = re.compile(r"phApp\.ddo\s*=\s*(\{.*?\});\s*(?:phApp\.|</script>)", re.S)
    for term in _terms(settings, ("credit risk", "model validation", "risk")):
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
    for term in _terms(settings, ("credit risk", "model validation", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}/services/rss/job/",
            params={"keywords": f"({term}) AND locationSearch:(India)"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        xml_text = _sanitize_xml(resp.text)
        entries = []
        try:
            root = ET.fromstring(xml_text)
            for it in root.findall(".//item"):
                entries.append((
                    (it.findtext("title") or "").strip(),
                    (it.findtext("link") or "").strip(),
                    (it.findtext("pubDate") or "").strip(),
                    it.findtext("description") or "",
                ))
        except ET.ParseError:
            soup = BeautifulSoup(xml_text, "html.parser")
            for it in soup.find_all("item"):
                t_el, l_el, p_el, d_el = it.find("title"), it.find("link"), it.find("pubdate"), it.find("description")
                link_val = ""
                if l_el:
                    link_val = (l_el.get_text(strip=True) or (str(l_el.next_sibling or "")).strip())
                entries.append((
                    t_el.get_text(strip=True) if t_el else "",
                    link_val,
                    p_el.get_text(strip=True) if p_el else "",
                    d_el.get_text(" ", strip=True) if d_el else "",
                ))
        for raw_title, raw_link, pub_raw, raw_desc in entries:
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
            link = raw_link.split("?")[0]
            if not link:
                continue
            m_id = re.search(r"/(\d+)/?$", link)
            jid = m_id.group(1) if m_id else stable_id(link)
            if jid in seen:
                continue
            seen.add(jid)
            posted_iso = None
            if pub_raw:
                try:
                    dt = parsedate_to_datetime(pub_raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    posted_iso = iso(dt)
                except (TypeError, ValueError):
                    posted_iso = None
            desc = clean_text(raw_desc)
            rows.append(
                _row(emp["name"], title, loc or "India", link, jid, "successfactors", posted_iso=posted_iso, description=desc)
            )
    return rows, "ok"


def goldman(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    rows, seen = [], set()
    max_pages = _max_pages(settings, 3)
    query = (
        "query GetRoles($searchQueryInput: RoleSearchQueryInput!) { "
        "roleSearch(searchQueryInput: $searchQueryInput) { "
        "totalCount items { roleId externalSource { sourceId } jobTitle corporateTitle division "
        "locations { city state country } shortDescription descriptionHtml lastPostedDate createdDate } } }"
    )
    for term in _terms(settings, terms[:4]):
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            body = {
                "operationName": "GetRoles",
                "variables": {
                    "searchQueryInput": {
                        "page": {"pageSize": 25, "pageNumber": page},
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
            if len(items) < 25:
                break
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
    max_pages = _max_pages(settings, 3)
    headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/html"}
    for term in _terms(settings, ("credit risk", "model validation", "risk")):
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            resp = http.get(
                f"https://{host}/search-jobs/results",
                params={
                    "ActiveFacetID": "1269750",
                    "CurrentPage": str(page + 1),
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
            links = soup.select("a[data-job-id]")
            for a in links:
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
            if len(links) < 25:
                break
    return rows, "ok"


def avature(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    path = cfg["path"].strip().rstrip("/")
    india_only = bool(cfg.get("india_only"))
    max_pages = _max_pages(settings, 3)
    search_terms = _terms(settings, ("credit risk", "model validation", "risk"))
    if not india_only:
        search_terms = [f"{term} India" for term in search_terms]
    rows, seen = [], set()
    for term in search_terms:
        quoted = quote(term)
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            resp = http.get(f"https://{host}{path}/{quoted}", params={"jobRecordsPerPage": "20", "jobOffset": str(page * 20)})
            if resp.status_code != 200:
                return rows, f"http_{resp.status_code}"
            soup = BeautifulSoup(resp.text or "", "html.parser")
            articles = soup.select("article.article--result")
            for art in articles:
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
            if len(articles) < 20:
                break
    return rows, "ok"


def beesite(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    country_id = cfg.get("country_id", 81)
    detail_base = cfg.get("detail_base", "https://careers.db.com/professionals/search-roles/#/professional/job/")
    rows, seen = [], set()
    for term in _terms(settings, terms[:4]):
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
    rows, seen = [], set()
    max_pages = _max_pages(settings, 3)
    for page in range(max_pages):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}/services/jobssearchservlet",
            params={"start": page * 200, "rows": 200, "search": "jobsByCountry", "country": "India"},
            headers={"Accept": "application/json"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        jobs_list = (resp.json() or {}).get("jobsList") or []
        for item in jobs_list:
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
        if len(jobs_list) < 200:
            break
    return rows, "ok"


def wellsfargo(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg.get("host", "www.wellsfargojobs.com").strip().rstrip("/")
    rows, seen = [], set()
    for term in _terms(settings, terms[:4]):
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
    max_pages = _max_pages(settings, 3)
    for term in _terms(settings, terms[:4]):
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            resp = http.get(
                f"https://{host}/en/search.json",
                params={"base_query": term, "country": "IND", "result_limit": 25, "offset": page * 25, "sort": "recent"},
                headers={"Accept": "application/json", "Accept-Encoding": "gzip, deflate"},
            )
            if resp.status_code != 200:
                return rows, f"http_{resp.status_code}"
            jobs = (resp.json() or {}).get("jobs") or []
            for item in jobs:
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
            if len(jobs) < 25:
                break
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


def darwinbox(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    rows, seen = [], set()
    max_pages = _max_pages(settings, 3)
    for page in range(1, max_pages + 1):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(
            f"https://{host}/ms/candidateapi/job",
            params={"page": page, "limit": 50},
            headers={"Accept": "application/json"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        payload = resp.json() or {}
        message = payload.get("message") if isinstance(payload, dict) else None
        jobs = (
            (message.get("jobs") if isinstance(message, dict) else None)
            or (payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), list) else None)
            or ((payload.get("data") or {}).get("jobs") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else None)
            or []
        )
        if not isinstance(jobs, list):
            return rows, "unexpected_response"
        for item in jobs:
            jid = str(item.get("id") or item.get("job_id") or "").strip()
            if not jid or jid in seen:
                continue
            title = (item.get("title") or item.get("job_title") or "").strip()
            locs = item.get("location") or item.get("tool_tip_locations") or item.get("cities") or ""
            if isinstance(locs, list):
                loc_text = ", ".join(str(x.get("name") if isinstance(x, dict) else x) for x in locs if x)
            else:
                loc_text = str(locs)
            in_india = cfg.get("india_only", True) or bool(INDIA.search(loc_text))
            if not in_india or not RELEVANT.search(title):
                continue
            seen.add(jid)
            url = (item.get("url") or item.get("apply_url") or f"https://{host}/ms/candidate/careers/{jid}").strip()
            if url.startswith("/"):
                url = f"https://{host}{url}"
            posted_raw = str(item.get("created_on") or item.get("posted_date") or "").strip()
            posted_date = posted_raw[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", posted_raw) else None
            desc = clean_text(item.get("description") or item.get("job_description") or "")
            rows.append(_row(emp["name"], title, loc_text or "India", url, jid, "darwinbox", posted_date=posted_date, description=desc or None))
        if len(jobs) < 50:
            break
    return rows, "ok"


def peoplestrong(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    api_path = cfg.get("api_path", "/api/cp/job/search")
    rows, seen = [], set()
    body = cfg.get("payload") or {"pageNumber": 1, "pageSize": 50, "searchText": "risk"}
    resp = http.post(f"https://{host}{api_path}", json=body, headers={"Accept": "application/json", "Content-Type": "application/json"})
    if resp.status_code != 200:
        resp = http.get(f"https://{host}{api_path}", headers={"Accept": "application/json"})
    if resp.status_code != 200:
        return rows, f"http_{resp.status_code}"
    data = resp.json() or {}
    items = (
        data.get("jobs") or data.get("data") or data.get("jobList")
        or ((data.get("response") or {}).get("jobs") if isinstance(data.get("response"), dict) else None)
        or []
    )
    if not isinstance(items, list):
        return rows, "unexpected_response"
    for item in items:
        jid = str(item.get("jobId") or item.get("id") or item.get("requisitionId") or "").strip()
        if not jid or jid in seen:
            continue
        title = (item.get("jobTitle") or item.get("title") or "").strip()
        loc = str(item.get("location") or item.get("city") or "India").strip()
        if not (cfg.get("india_only", True) or INDIA.search(loc)) or not RELEVANT.search(title):
            continue
        seen.add(jid)
        url = (item.get("jobUrl") or item.get("applyUrl") or f"https://{host}/job/{jid}").strip()
        if url.startswith("/"):
            url = f"https://{host}{url}"
        posted_raw = str(item.get("postedDate") or item.get("createdDate") or "").strip()
        posted_date = posted_raw[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", posted_raw) else None
        desc = clean_text(item.get("jobDescription") or item.get("description") or "")
        rows.append(_row(emp["name"], title, loc, url, jid, "peoplestrong", posted_date=posted_date, description=desc or None))
    return rows, "ok"


def brassring(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    path = cfg.get("path", "/TGnewUI/Search/Ajax/ProcessSortAndShowMoreJobs").strip()
    rows, seen = [], set()
    partner_id = cfg.get("partner_id", "")
    site_id = cfg.get("site_id", "")
    if path.startswith("/TGnewUI"):
        payload = {
            "partnerId": str(partner_id),
            "siteId": str(site_id),
            "keyword": cfg.get("keyword", "credit risk"),
            "location": cfg.get("location", "India"),
            "keywordCustomSolrFields": "",
            "locationCustomSolrFields": "",
            "linkId": "0",
            "Latitude": 0,
            "Longitude": 0,
            "facetfilterfields": {"Facet": []},
            "powersearchoptions": {"PowerSearchOption": []},
            "SortType": "LastUpdated",
            "pageNumber": 1,
            "encryptedSessionValue": "",
        }
        resp = http.post(f"https://{host}{path}", json=payload, headers={"Accept": "application/json", "Content-Type": "application/json"})
    else:
        resp = http.get(f"https://{host}{path}", params={"keyword": "risk", "location": "India"}, headers={"Accept": "application/json"})
    if resp.status_code != 200:
        return rows, f"http_{resp.status_code}"
    data = resp.json() or {}
    jobs = (
        (((data.get("Jobs") or {}).get("Job")) if isinstance(data.get("Jobs"), dict) else None)
        or data.get("jobs") or []
    )
    if not isinstance(jobs, list):
        return rows, "unexpected_response"
    for item in jobs:
        if isinstance(item, dict) and isinstance(item.get("Questions"), list):
            qmap = {q.get("QuestionName"): (q.get("Value") or "") for q in item["Questions"] if isinstance(q, dict)}
            title = qmap.get("jobtitle") or ""
            loc = qmap.get("formtext23") or qmap.get("location") or ""
            jid = str(qmap.get("reqid") or item.get("Link") or "")
            url = (item.get("Link") or "").strip()
            posted_raw = str(qmap.get("lastupdated") or "")
        else:
            title = (item.get("title") or "").strip()
            loc = str(item.get("location") or "")
            jid = str(item.get("id") or "")
            url = (item.get("url") or "").strip()
            posted_raw = str(item.get("posted_date") or "")
        if not jid or jid in seen or not RELEVANT.search(title) or not INDIA.search(loc):
            continue
        seen.add(jid)
        if url.startswith("/"):
            url = f"https://{host}{url}"
        posted_date = _parse_radancy_date(posted_raw, now_utc()) or (posted_raw[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", posted_raw) else None)
        rows.append(_row(emp["name"], title, loc or "India", url or f"https://{host}/", jid, "brassring", posted_date=posted_date))
    return rows, "ok"


def icims(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    host = cfg["host"].strip().rstrip("/")
    rows, seen = [], set()
    max_pages = _max_pages(settings, 2)
    for term in _terms(settings, ("credit risk", "risk")):
        for page in range(max_pages):
            if budget.spent:
                return rows, "budget_exhausted"
            resp = http.get(
                f"https://{host}/jobs/search",
                params={"ss": "1", "in_iframe": "1", "searchKeyword": term, "pr": str(page)},
            )
            if resp.status_code != 200:
                return rows, f"http_{resp.status_code}"
            soup = BeautifulSoup(resp.text or "", "html.parser")
            cards = soup.select(".iCIMS_JobsTable .row, div[class*='iCIMS_JobRow']")
            found_on_page = 0
            for card in cards:
                a = card.select_one("a[href*='/jobs/']")
                if not a:
                    continue
                found_on_page += 1
                title = a.get_text(" ", strip=True)
                href = (a.get("href") or "").strip()
                if href.startswith("/"):
                    href = f"https://{host}{href}"
                m_id = re.search(r"/jobs/(\d+)/", href)
                jid = m_id.group(1) if m_id else stable_id(href)
                if jid in seen:
                    continue
                text = card.get_text(" | ", strip=True)
                if US_INDIANA_RX.search(text) or not INDIA.search(text) or not RELEVANT.search(title):
                    continue
                parts = [p.strip() for p in text.split("|") if p.strip()]
                loc = next((p for p in parts if INDIA.search(p) and p != title), "India")
                seen.add(jid)
                rows.append(_row(emp["name"], title, loc, href.split("?")[0], jid, "icims"))
            if found_on_page < 20:
                break
    return rows, "ok"


def workable(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    account = cfg["account"].strip()
    rows, seen = [], set()
    for term in _terms(settings, ("credit risk", "risk")):
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.post(
            f"https://apply.workable.com/api/v3/accounts/{account}/jobs",
            json={"query": term, "location": [{"countryCode": "IN"}], "department": [], "worktype": []},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        results = (resp.json() or {}).get("results") or []
        for item in results:
            jid = str(item.get("shortcode") or item.get("id") or "").strip()
            if not jid or jid in seen:
                continue
            title = (item.get("title") or "").strip()
            loc_obj = item.get("location") or {}
            loc_text = ", ".join(str(x) for x in (loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country")) if x)
            country_code = str(loc_obj.get("countryCode") or "").upper()
            if (country_code != "IN" and not INDIA.search(loc_text)) or not RELEVANT.search(title):
                continue
            seen.add(jid)
            url = f"https://apply.workable.com/{account}/j/{jid}/"
            posted_raw = str(item.get("published") or "").strip()
            posted_iso = posted_raw if "T" in posted_raw else None
            posted_date = posted_raw[:10] if posted_raw and not posted_iso else None
            rows.append(_row(emp["name"], title, loc_text or "India", url, jid, "workable", posted_iso=posted_iso, posted_date=posted_date))
    return rows, "ok"


def _extract_jsonld_job_postings(markup: str) -> list[dict]:
    soup = BeautifulSoup(markup or "", "html.parser")
    out = []
    for script in soup.select('script[type="application/ld+json"]'):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop(0)
            if isinstance(obj, dict):
                typ = obj.get("@type")
                if typ == "JobPosting" or (isinstance(typ, list) and "JobPosting" in typ):
                    out.append(obj)
                if isinstance(obj.get("@graph"), list):
                    stack.extend(obj["@graph"])
            elif isinstance(obj, list):
                stack.extend(obj)
    return out


def _jsonld_location(posting: dict) -> str:
    locs = posting.get("jobLocation") or []
    if isinstance(locs, dict):
        locs = [locs]
    parts = []
    for loc in locs:
        if isinstance(loc, str):
            parts.append(loc)
        elif isinstance(loc, dict):
            addr = loc.get("address")
            if isinstance(addr, str):
                parts.append(addr)
            elif isinstance(addr, dict):
                parts.append(", ".join(str(x) for x in (addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")) if x))
    return " ; ".join(p for p in parts if p)


def jsonld_sitemap(http: Http, emp: dict, cfg: dict, terms, settings, budget: Budget):
    rows, seen = [], set()
    urls = list(cfg.get("urls") or [])
    if cfg.get("sitemap_url"):
        resp = http.get(cfg["sitemap_url"])
        if resp.status_code != 200:
            return rows, f"http_{resp.status_code}"
        pattern = re.compile(cfg.get("url_pattern") or r"/jobs?/|/careers?/|/role/", re.I)
        locs = re.findall(r"<loc>\s*([^<]+?)\s*</loc>", resp.text or "")
        urls.extend([u for u in locs if pattern.search(u)][:40])
    for url in urls[:40]:
        if budget.spent:
            return rows, "budget_exhausted"
        resp = http.get(url)
        if resp.status_code != 200:
            continue
        for posting in _extract_jsonld_job_postings(resp.text or ""):
            title = (posting.get("title") or "").strip()
            loc_text = _jsonld_location(posting)
            in_india = cfg.get("india_only", False) or (bool(INDIA.search(loc_text)) and not US_INDIANA_RX.search(loc_text))
            if not title or not in_india or not RELEVANT.search(title):
                continue
            ident = posting.get("identifier")
            if isinstance(ident, dict):
                jid = str(ident.get("value") or "")
            else:
                jid = str(ident or "")
            job_url = (posting.get("url") or url).strip()
            jid = jid or stable_id(job_url)
            if jid in seen:
                continue
            seen.add(jid)
            posted_raw = str(posting.get("datePosted") or "").strip()
            posted_iso = posted_raw if "T" in posted_raw else None
            posted_date = posted_raw[:10] if posted_raw and not posted_iso else None
            desc = clean_text(posting.get("description") or "")
            rows.append(_row(emp["name"], title, loc_text or "India", job_url, jid, "jsonld_sitemap",
                             posted_iso=posted_iso, posted_date=posted_date, description=desc or None))
    return rows, "ok"


def fetch_detail(http: Http, url: str, platform: str, job_id: str = "", emp_ats: dict | None = None) -> dict:
    """Fetch a full ATS job description for title-only or teaser-only roles."""
    cfg = emp_ats or {}
    try:
        if platform == "smartrecruiters" and cfg.get("company") and job_id:
            resp = http.get(f"https://api.smartrecruiters.com/v1/companies/{cfg['company']}/postings/{job_id}",
                            headers={"Accept": "application/json"})
            if resp.status_code == 200:
                sections = (((resp.json() or {}).get("jobAd") or {}).get("sections") or {})
                text = "\n".join(clean_text(s.get("text") or "") for s in sections.values() if isinstance(s, dict) and s.get("text"))
                if len(text) >= 200:
                    return {"description": text[:8000]}
        elif platform == "oracle" and cfg.get("host") and cfg.get("site") and job_id:
            host = cfg["host"].rstrip("/")
            resp = http.get(
                f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails",
                params={"onlyData": "true", "finder": f'ById;Id="{job_id}",siteNumber={cfg["site"]}'},
                headers={"Accept": "application/json"},
            )
            if resp.status_code == 200:
                items = (resp.json() or {}).get("items") or []
                if items:
                    item = items[0]
                    parts = [
                        clean_text(item.get("ExternalDescriptionStr") or ""),
                        clean_text(item.get("ExternalQualificationsStr") or ""),
                        clean_text(item.get("ExternalResponsibilitiesStr") or ""),
                    ]
                    text = "\n".join(p for p in parts if p)
                    if len(text) >= 200:
                        return {"description": text[:8000]}
        if not url or not url.startswith(("http://", "https://")):
            return {}
        resp = http.get(url, headers={"Accept": "text/html,application/xhtml+xml"})
        if resp.status_code != 200:
            return {}
        markup = resp.text or ""
        for posting in _extract_jsonld_job_postings(markup):
            desc = clean_text(posting.get("description") or "")
            if len(desc) >= 200:
                out = {"description": desc[:8000]}
                if posting.get("datePosted"):
                    out["posted_date"] = str(posting["datePosted"])[:10]
                return out
        soup = BeautifulSoup(markup, "html.parser")
        for sel in ("[class*='job-description']", "[class*='jobDescription']", "[class*='description']", "article", "main"):
            el = soup.select_one(sel)
            if el:
                text = clean_text(str(el))
                if len(text) >= 200:
                    return {"description": text[:8000]}
    except Exception:
        return {}
    return {}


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
    "darwinbox": darwinbox,
    "peoplestrong": peoplestrong,
    "brassring": brassring,
    "icims": icims,
    "workable": workable,
    "jsonld_sitemap": jsonld_sitemap,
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
