"""Scan orchestration in six phases.

  1 LinkedIn skill searches    4 Career-portal (ATS) checks
  2 LinkedIn company scans     5 Deduplication, enrichment and ranking
  3 Naukri.com, job alerts     6 Scoring, top-10 digest and publication

LinkedIn tolerates a limited number of requests per run, so the work that finds the
most roles goes first: skill searches, then descriptions, then company scans.
"""
from __future__ import annotations

import argparse
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import adzuna, alerts, ats, linkedin, naukri, requirements
from .common import (CONFIG, DATA, STATE, Budget, Http, age_hours, iso, load_json, norm, norm_company, norm_title,
                     now_utc, parse_iso, posted_estimate, relative_bounds, save_json, stable_id)
from .descriptions import save_descriptions
from .scoring import Scorer

PRECISION_RANK = {"hour": 3, "day": 2, "coarse": 1, "updated": 0, "alert": 0, None: -1}
ARCHIVE = STATE / "archive.json"
LISTING_PLATFORMS = frozenset({"linkedin", "naukri"})  # their ids name an advert; an employer portal's id names the vacancy
SAME_BATCH = timedelta(hours=72)  # requisitions with one title posted this close together are one hiring round
DETAIL_FIELDS = ("description", "seniority_level", "employment_type", "job_function", "industries",
                 "applicants_text", "applicants_n", "apply_url", "closed")

IDS_RULE = 2  # bump to re-resolve LinkedIn company ids after the matching rule changes
COMPANY_BATCH_SIZE = 8
COMPANY_BATCH_MAX_IDS = 30


class _CountingHttp:
    """Per-employer proxy around a shared vendor-paced Http client."""

    def __init__(self, inner):
        self._inner = inner
        self.requests = 0

    def get(self, url, **kwargs):
        self.requests += 1
        return self._inner.get(url, **kwargs)

    def post(self, url, **kwargs):
        self.requests += 1
        return self._inner.post(url, **kwargs)


class Scan:
    def __init__(self, args):
        self.args = args
        self.employers = load_json(CONFIG / "gcc_employers.json") or load_json(CONFIG / "employers.json")
        self.scoring = load_json(CONFIG / "scoring.json")
        self.search = load_json(CONFIG / "search.json")
        self.scorer = Scorer(self.scoring, self.employers)
        self.req_terms = requirements.compile_terms(self.scoring)
        self.archive = load_json(ARCHIVE, {}) or {}
        self.archive.setdefault("jobs", {})
        self.archive.setdefault("sources", {})
        self.archive.setdefault("learned", {})
        self.archive.setdefault("history", [])
        self.archive.setdefault("li_ok", {})
        for job in self.archive["jobs"].values():
            # First scan only: company scans matched on keywords alone, so one listing was credited to dozens of
            # employers' queries. Those credits are wrong; drop them.
            for src in job.get("sources", {}).values():
                company_runs = [v for v in src.get("via", []) if v.startswith("C")]
                if len(company_runs) > 10:
                    src["via"] = [v for v in src["via"] if not v.startswith("C")]
        self.started = now_utc()
        self.phases, self.queries, self.ats_status = [], [], {}
        self.observations = []
        self.sources = {}
        self.funnel = {}
        self.windows = self.scoring["windows"]
        self.li_http = Http(
            min_gap=float(os.environ.get("LI_MIN_GAP", 1.8)),
            max_gap=float(os.environ.get("LI_MAX_GAP", 3.4)),
            retry_429=True,
            retry_429_base=2.0,
            retry_429_cap=12.0,
        )
        self.guard = linkedin.ThrottleGuard()
        self.details = {"read": 0, "failed": 0, "unread": 0}
        self.ats_details = {"read": 0, "failed": 0, "unread": 0}
        self.touched = set()
        self.li_req_offset = 0
        self.li_throttle_offset = 0
        self.li_aborted_override = False

    # ------------------------------------------------------------ helpers
    def phase(self, number, name):
        entry = {"id": number, "name": name, "state": "running", "started": iso(now_utc())}
        self.phases.append(entry)
        entry["_t"] = time.monotonic()
        print(f"\n== Phase {number}: {name}", flush=True)
        return entry

    def close(self, entry, state, **detail):
        entry["state"] = state
        entry["seconds"] = round(time.monotonic() - entry.pop("_t"), 1)
        entry.update(detail)
        print(f"   -> {state} in {entry['seconds']}s {detail}", flush=True)

    def observe(self, row, seen_at, estimate, via, window=None, assume_india=False, targeted=False):
        self.observations.append({**row, "seen_at": seen_at, "estimate": estimate, "via": via, "window": window,
                                  "assume_india": assume_india, "targeted": targeted})

    def prepare_companies(self, queries):
        """Prepare searches without HTTP and return the ones worth sending.

        Without a cached company id LinkedIn can only match the employer's name as a keyword, which returns
        pages of other employers' listings. Those scans are sent only when company_keyword_fallback is on;
        otherwise the employer waits until refresh_company_ids finds its id, and skill searches still cover it.
        """
        fallback = self.search["linkedin"].get("company_keyword_fallback", False)
        ready = []
        for q in queries:
            entry = self.archive["learned"].get(q["employer_id"], {})
            hits = entry.get("linkedin_ids") if entry.get("ids_rule") == IDS_RULE else None
            if hits:
                q.update(company_ids=[h["id"] for h in hits], keywords=linkedin.or_terms(self.search["linkedin"]["company_terms"]),
                         mode="company_filter", company_names=[h["name"] for h in hits])
                ready.append(q)
            else:
                q["mode"] = "keyword"
                if fallback:
                    ready.append(q)
        # The longest-waiting employer goes first, so a scan that stops early does not always miss the same ones.
        return self.oldest_first(ready)

    def oldest_first(self, queries):
        """Order searches by their last success: never-completed ones first, the given order as the tie-break."""
        return sorted(queries, key=lambda q: self.archive["li_ok"].get(self.ok_key(q)) or "")

    @staticmethod
    def ok_key(q):
        return q.get("employer_id") or q["id"]

    def window_for(self, q):
        """Hours to search back: the primary window, stretched to cover the time since this query last finished.

        A query missed by a throttled run catches up on the next one, so no second pass over a longer window is needed.
        """
        primary, longest = self.windows["primary_hours"], self.windows["secondary_hours"]
        last = parse_iso(self.archive["li_ok"].get(self.ok_key(q)))
        if not last:
            return longest
        return min(longest, max(primary, int(age_hours(last, self.started)) + 4))

    def refresh_company_ids(self, queries, budget):
        """Best-effort cache maintenance for future scans, after all LinkedIn job reads."""
        stats = {"attempted": 0, "refreshed": 0}
        employers = {e["id"]: e for e in self.employers["employers"]}
        stale = self.started - timedelta(days=30)
        # pages that share an employer's name but are not the employer (stadiums, fan pages, foreign branches)
        reject = re.compile(self.search["linkedin"].get("company_name_reject") or r"(?!)", re.I)
        # Employers with no id yet come first (until one is found they have no company scan), technology firms last.
        for q in sorted(queries, key=lambda q: (q.get("mode") == "company_filter", employers[q["employer_id"]]["tier"] == "E1")):
            if budget.spent or self.guard.aborted or stats["attempted"] >= 25:
                break
            emp = employers[q["employer_id"]]
            entry = self.archive["learned"].setdefault(emp["id"], {})
            checked = parse_iso(entry.get("ids_at")) if entry.get("ids_rule") == IDS_RULE else None
            if not checked or checked < stale:
                names = list(dict.fromkeys([emp["query"], emp["name"]]))
                accept = lambda label, emp=emp: (not reject.search(label or "")  # noqa: E731
                                                 and (self.scorer.match_employer(label) or {}).get("id") == emp["id"])
                stats["attempted"] += 1
                try:
                    hits = linkedin.resolve_company_ids(self.li_http, names, accept)
                except linkedin.Throttled as exc:
                    self.guard.events += 1
                    stats["stopped"] = str(exc)
                    break
                except ConnectionError as exc:
                    stats["stopped"] = str(exc)[:160]
                    break
                entry["linkedin_ids"], entry["ids_at"], entry["ids_rule"] = hits, iso(self.started), IDS_RULE
                stats["refreshed"] += 1
        return stats

    # ------------------------------------------------------------ LinkedIn
    def linkedin_queries(self):
        li = self.search["linkedin"]
        company, skill = [], []
        for emp in self.employers["employers"]:
            if emp.get("same_as") or emp.get("linkedin_scan") is False:
                continue
            company.append({"id": f"C{emp['n']:02d}", "kind": "company", "label": emp["name"], "employer_id": emp["id"],
                            "keywords": linkedin.company_keywords(emp["query"], li["company_terms"]),
                            "location": "India", "max_pages": li["max_pages_company"]})
        for q in li["skill_queries"]:
            for index, location in enumerate(q.get("locations") or ["India"]):
                entry = {"id": q["id"] + (chr(97 + index) if q.get("locations") else ""), "kind": "skill", "label": q["label"],
                         "set": q["set"], "keywords": q["keywords"], "location": location, "max_pages": q.get("max_pages") or li["max_pages_skill"]}
                if q.get("experience_levels"):
                    entry["experience_levels"] = q["experience_levels"]
                if q.get("sort_by"):
                    entry["sort_by"] = q["sort_by"]
                skill.append(entry)
        skill = self.oldest_first(skill)
        if self.args.max_queries:
            company, skill = company[: self.args.max_queries], skill[: max(1, self.args.max_queries // 3)]
        return company, skill

    @staticmethod
    def _batch_company_queries(queries):
        """Pack consecutive company_filter queries into multi-company f_C batches while preserving order."""
        groups, cur, cur_key, cur_ids = [], [], None, 0
        for q in queries:
            ids = q.get("company_ids") or []
            if q.get("kind") == "company" and q.get("mode") == "company_filter" and ids:
                key = (q["keywords"], q["location"])
                if cur and key == cur_key and len(cur) < COMPANY_BATCH_SIZE and cur_ids + len(ids) <= COMPANY_BATCH_MAX_IDS:
                    cur.append(q)
                    cur_ids += len(ids)
                else:
                    if cur:
                        groups.append(cur)
                    cur, cur_key, cur_ids = [q], key, len(ids)
            else:
                if cur:
                    groups.append(cur)
                    cur, cur_key, cur_ids = [], None, 0
                groups.append([q])
        if cur:
            groups.append(cur)
        return groups

    def _attribute_batch_card(self, card, group):
        emp_ids = {q["employer_id"]: q for q in group}
        raw = card.get("company") or ""
        matched = self.scorer.match_employer(raw)
        if matched and matched["id"] in emp_ids:
            return matched["id"]
        low = raw.strip().lower()
        if low:
            for q in group:
                names = [q["label"].lower()] + [n.lower() for n in (q.get("company_names") or [])]
                if any(low == n or low in n or n in low for n in names if n):
                    return q["employer_id"]
        return group[0]["employer_id"]

    def _make_li_record(self, q, hours):
        record = {k: q[k] for k in ("id", "kind", "label", "keywords", "location", "mode", "company_names") if k in q}
        record.update(employer_id=q.get("employer_id"), set=q.get("set"), window_hours=hours)
        return record

    def _observe_li_cards(self, cards, q, seen_at, hours):
        for card in cards:
            estimate = posted_estimate(seen_at, linkedin.card_bounds(card), hours)
            self.observe({**card, "platform": "linkedin"}, seen_at, estimate, q["id"], window=hours, assume_india=True,
                         targeted=q.get("mode") == "company_filter")

    def run_linkedin(self, queries, budget):
        done = 0
        retry_slots = []
        for group in self._batch_company_queries(queries):
            if len(group) == 1:
                q = group[0]
                hours = self.window_for(q)
                seconds = int(hours * 3600)
                record = self._make_li_record(q, hours)
                if self.guard.aborted or budget.spent:
                    record.update(state="skipped_throttled" if self.guard.aborted else "skipped_budget", returned=0)
                    self.queries.append(record)
                    continue
                seen_at = now_utc()
                def _call_search(q=q, seconds=seconds):
                    kw = {}
                    if q.get("experience_levels"):
                        kw["experience_levels"] = q["experience_levels"]
                    if q.get("sort_by") and q["sort_by"] != "DD":
                        kw["sort_by"] = q["sort_by"]
                    return linkedin.search(self.li_http, q["keywords"], q["location"], seconds, q["max_pages"], budget, q.get("company_ids"), **kw)

                try:
                    result = self.guard.run(_call_search, budget)
                except ConnectionError as exc:
                    result = [], {"state": "network_error", "error": str(exc)[:160], "returned": 0}
                if result is None:
                    record.update(state="throttled", returned=0)
                    retry_slots.append((len(self.queries), q, hours))
                else:
                    cards, status = result
                    record.update(status)
                    self._observe_li_cards(cards, q, seen_at, hours)
                    if status["state"] == "ok":
                        done += 1
                        self.archive["li_ok"][self.ok_key(q)] = iso(seen_at)
                self.queries.append(record)
                print(f"   {record['id']} {record['label'][:34]:34} {hours}h -> {record.get('state')} {record.get('returned', 0)}", flush=True)
                continue

            # Multi-company f_C batch
            hours = max(self.window_for(q) for q in group)
            seconds = int(hours * 3600)
            max_pages = max(q["max_pages"] for q in group)
            batch_ids = list(dict.fromkeys(cid for q in group for cid in q["company_ids"]))
            if self.guard.aborted or budget.spent:
                state = "skipped_throttled" if self.guard.aborted else "skipped_budget"
                for q in group:
                    record = self._make_li_record(q, hours)
                    record.update(state=state, returned=0)
                    self.queries.append(record)
                continue
            seen_at = now_utc()
            try:
                result = self.guard.run(lambda: linkedin.search(self.li_http, group[0]["keywords"], group[0]["location"], seconds, max_pages, budget, batch_ids), budget)
            except ConnectionError as exc:
                result = [], {"state": "network_error", "error": str(exc)[:160], "returned": 0}
            if result is None:
                for q in group:
                    record = self._make_li_record(q, hours)
                    record.update(state="throttled", returned=0)
                    retry_slots.append((len(self.queries), q, hours))
                    self.queries.append(record)
                print(f"   BATCH[{len(group)}] ({len(batch_ids)} ids) {hours}h -> throttled 0", flush=True)
                continue
            cards, status = result
            if status["state"] != "ok":
                for q in group:
                    record = self._make_li_record(q, hours)
                    record.update(status)
                    self.queries.append(record)
                print(f"   BATCH[{len(group)}] ({len(batch_ids)} ids) {hours}h -> {status['state']} 0", flush=True)
                continue
            by_emp = {q["employer_id"]: [] for q in group}
            for card in cards:
                by_emp[self._attribute_batch_card(card, group)].append(card)
            batch_capped = bool(status.get("capped"))
            print(f"   BATCH[{len(group)}] ({len(batch_ids)} ids) {hours}h -> ok {len(cards)} (pages={status.get('pages', 0)}{' capped' if batch_capped else ''})", flush=True)
            for q in group:
                emp_cards = by_emp[q["employer_id"]]
                emp_pages = status.get("pages", 0)
                emp_capped = False
                if batch_capped and len(emp_cards) < 5 and not budget.spent and not self.guard.aborted:
                    try:
                        sub = self.guard.run(lambda q=q, seconds=seconds: linkedin.search(self.li_http, q["keywords"], q["location"], seconds, q["max_pages"], budget, q["company_ids"]), budget)
                    except ConnectionError:
                        sub = None
                    if sub is not None and sub[1].get("state") == "ok":
                        sub_cards, sub_status = sub
                        seen_jids = {c["job_id"] for c in emp_cards}
                        for c in sub_cards:
                            if c["job_id"] not in seen_jids:
                                emp_cards.append(c)
                                seen_jids.add(c["job_id"])
                        emp_pages = sub_status.get("pages", emp_pages)
                        emp_capped = bool(sub_status.get("capped"))
                    elif sub is None:
                        emp_capped = True
                self._observe_li_cards(emp_cards, q, seen_at, hours)
                record = self._make_li_record(q, hours)
                record.update(state="ok", pages=emp_pages, returned=len(emp_cards), capped=emp_capped, batched=True)
                self.queries.append(record)
                self.archive["li_ok"][self.ok_key(q)] = iso(seen_at)
                done += 1

        # End-of-phase retry for a small number of straggler throttled queries.
        if retry_slots and not self.guard.aborted and budget.left > 60:
            for idx, q, hours in retry_slots:
                if self.guard.aborted or budget.left <= 60:
                    break
                seen_at = now_utc()
                seconds = int(hours * 3600)
                def _call_search(q=q, seconds=seconds):
                    kw = {}
                    if q.get("experience_levels"):
                        kw["experience_levels"] = q["experience_levels"]
                    if q.get("sort_by") and q["sort_by"] != "DD":
                        kw["sort_by"] = q["sort_by"]
                    return linkedin.search(self.li_http, q["keywords"], q["location"], seconds, q["max_pages"], budget, q.get("company_ids"), **kw)

                try:
                    result = self.guard.run(_call_search, budget)
                except ConnectionError as exc:
                    result = [], {"state": "network_error", "error": str(exc)[:160], "returned": 0}
                if result is not None:
                    cards, status = result
                    self.queries[idx].update(status)
                    self.queries[idx]["retried"] = True
                    self._observe_li_cards(cards, q, seen_at, hours)
                    if status["state"] == "ok":
                        done += 1
                        self.archive["li_ok"][self.ok_key(q)] = iso(seen_at)
                    print(f"   RETRY {q['id']} {q['label'][:30]:30} {hours}h -> {status.get('state')} {status.get('returned', 0)}", flush=True)
        return done

    def search_counts(self, planned):
        records = self.queries[-planned:] if planned else []
        states = Counter(r["state"] for r in records)
        skipped = sum(n for state, n in states.items() if state.startswith("skipped_"))
        return {"attempted": planned - skipped, "outcomes": dict(states)}

    # ------------------------------------------------------------ ATS
    def run_ats(self, budget):
        targets = [e for e in self.employers["employers"] if e.get("ats") and not e.get("same_as")]
        seen_ids = {e["id"] for e in targets}
        for extra in load_json(CONFIG / "gcc_listing_sources.json", []) or []:
            if extra.get("id") not in seen_ids:
                targets.append(extra)
                seen_ids.add(extra["id"])

        # Interleave by ATS vendor so parallel workers and --max-queries sample spread load across vendors.
        order = ("oracle", "goldman", "beesite", "bofa", "wellsfargo", "amazon", "atlassian", "eightfold", "phenom", "radancy", "avature", "successfactors", "greenhouse", "lever", "smartrecruiters", "ashby", "darwinbox", "peoplestrong", "brassring", "icims", "workable", "jsonld_sitemap", "public_listings", "workday")
        buckets = {k: [] for k in order}
        other = []
        for emp in targets:
            t = emp["ats"]["type"]
            if t in buckets:
                buckets[t].append(emp)
            else:
                other.append(emp)
        interleaved = []
        while any(buckets.values()):
            for k in order:
                if buckets[k]:
                    interleaved.append(buckets[k].pop(0))
        interleaved.extend(other)
        targets = interleaved

        if self.args.max_queries:
            targets = targets[: self.args.max_queries]
        settings, terms = self.search["ats"], self.search["ats"]["search_terms"]

        shared_http = Http(
            min_gap=0.35,
            max_gap=0.75,
            timeout=20,
            retry_429=True,
            vendor_gaps={
                "myworkdayjobs.com": (2.5, 4.0),
                "boards-api.greenhouse.io": (0.2, 0.45),
                "api.lever.co": (0.25, 0.5),
                "api.smartrecruiters.com": (0.3, 0.6),
                "api.ashbyhq.com": (0.25, 0.5),
            },
        )
        wd_lock = threading.Lock()
        wd_state = {"strikes": 0, "aborted": False}

        def work(emp):
            emp_type = emp["ats"]["type"]
            if emp_type == "workday":
                with wd_lock:
                    aborted = wd_state["aborted"]
                if aborted:
                    return emp, [], {"state": "skipped_throttled", "error": "Workday throttled/challenged on this runner"}, now_utc(), 0
            http = _CountingHttp(shared_http)
            seen_at = now_utc()
            rows, status = ats.scan_employer(http, emp, terms, settings, budget)
            if emp_type == "workday":
                with wd_lock:
                    if status["state"] == "ok":
                        wd_state["strikes"] = 0
                    elif status["state"] in ("blocked", "throttled"):
                        wd_state["strikes"] += 1
                        if wd_state["strikes"] >= 3:
                            wd_state["aborted"] = True
                        else:
                            shared_http.cooldown("myworkdayjobs.com", 15.0)
            return emp, rows, status, seen_at, http.requests

        found = {}
        with ThreadPoolExecutor(max_workers=10) as pool:
            for emp, rows, status, seen_at, requests_made in pool.map(work, targets):
                status.update(name=emp["name"], type=emp["ats"]["type"], requests=requests_made,
                              previously_verified=bool(emp["ats"].get("verified")))
                self.ats_status[emp["id"]] = status
                key = "ats:" + emp["id"]
                src = self.archive["sources"].setdefault(key, {})
                if status["state"] == "ok":
                    src.setdefault("first_ok", iso(seen_at))
                    src["last_ok"] = iso(seen_at)
                for row in rows:
                    self.observe(row, seen_at, ats.posted_from_row(row, seen_at), key, assume_india=True)
                    found.setdefault(emp["id"], set()).add(str(row.get("job_id")))
                print(f"   {emp['name'][:30]:30} {emp['ats']['type']:15} {status['state']} {status.get('returned', '')} {status.get('error', '')}", flush=True)
        return self.run_extra_terms(shared_http, targets, found, budget)

    def run_extra_terms(self, http, targets, found, budget):
        """Second pass over the portals that answered, with the next few of the extra search terms.

        The terms take turns, so all of them run every few scans for a small number of requests each time. A portal
        type that is failing, or starts to, gets no extra requests. A failure here never marks the portal as a gap.
        """
        settings = self.search["ats"]
        extra, size = settings.get("extra_terms") or [], settings.get("extra_terms_per_scan", 2)
        if not extra or budget.spent:
            return {}
        turn = self.archive.get("extra_turn", 0) % len(extra)
        terms = [extra[(turn + i) % len(extra)] for i in range(min(size, len(extra)))]
        self.archive["extra_turn"] = (turn + len(terms)) % len(extra)
        asked, answered = Counter(), Counter()
        for emp in targets:
            asked[emp["ats"]["type"]] += 1
            answered[emp["ats"]["type"]] += self.ats_status[emp["id"]]["state"] == "ok"
        lock = threading.Lock()
        strikes = {t: 0 if answered[t] * 2 >= asked[t] else 3 for t in asked}
        ready = [e for e in targets if e["ats"]["type"] in ats.EXTRA_TERM_TYPES and self.ats_status[e["id"]]["state"] == "ok"]

        def work(emp):
            vendor = emp["ats"]["type"]
            with lock:
                if strikes[vendor] >= 3 or budget.spent:
                    return emp, [], None, now_utc(), 0
            counted, seen_at = _CountingHttp(http), now_utc()
            rows, status = ats.scan_employer(counted, emp, terms, {**settings, "only_terms": terms}, budget)
            with lock:
                if status["state"] == "ok" and strikes[vendor] < 3:
                    strikes[vendor] = 0
                elif status["state"] not in ("ok", "budget_exhausted"):
                    strikes[vendor] += 3 if status["state"] in ("blocked", "throttled") else 1
            return emp, rows, status, seen_at, counted.requests

        summary = Counter()
        with ThreadPoolExecutor(max_workers=10) as pool:
            for emp, rows, status, seen_at, requests_made in pool.map(work, ready):
                summary["requests"] += requests_made
                if status is None:
                    summary["skipped"] += 1
                    continue
                summary["answered" if status["state"] == "ok" else "failed"] += 1
                new = [r for r in rows if str(r.get("job_id")) not in found.get(emp["id"], ())]
                for row in new:
                    self.observe(row, seen_at, ats.posted_from_row(row, seen_at), "ats:" + emp["id"], assume_india=True)
                summary["listings"] += len(new)
                record = self.ats_status[emp["id"]]
                record["requests"] += requests_made
                record["returned"] = record.get("returned", 0) + len(new)
        return {"extra_terms": ", ".join(terms), "extra_requests": summary["requests"], "extra_listings": summary["listings"],
                "extra_portals": f"{summary['answered']} answered, {summary['failed']} failed, {summary['skipped']} skipped"}

    # ------------------------------------------------------------ merge
    _DROP_QUERY_KEYS = frozenset({"trk", "refid", "trackingid", "position", "pagenum", "currentpage", "source"})

    @classmethod
    def _norm_url(cls, url: str | None) -> str:
        if not url:
            return ""
        try:
            parts = urlsplit(str(url).strip())
        except ValueError:
            return str(url).strip().rstrip("/").lower()
        scheme = (parts.scheme or "").lower()
        netloc = (parts.netloc or "").lower()
        path = parts.path.rstrip("/")
        if not scheme or not netloc:
            return ""
        kept_q = [
            (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if not k.lower().startswith("utm_") and k.lower() not in cls._DROP_QUERY_KEYS
        ]
        if "linkedin.com" in netloc and "/jobs/view/" in path:
            kept_q = []
        return urlunsplit((scheme, netloc, path, urlencode(kept_q), ""))

    def role_key_for(self, job: dict) -> str:
        """Employer + title, plus the requisition id for a later vacancy that reuses an earlier one's title."""
        base = self.base_role_key(job)
        return f"{base}|{job['vacancy']}" if job.get("vacancy") else base

    def base_role_key(self, job: dict) -> str:
        emp = self.scorer.match_employer(job.get("company", ""))
        company_key = emp["id"] if emp else norm_company(job.get("company", ""))
        title = job.get("title", "")
        if job.get("generic_candidate") or not self.scorer.role_fit(title)[0]:
            text = norm(job.get("description") or job.get("excerpt") or "")[:180]
            if len(text) >= 60:
                return f"{company_key}|generic|{stable_id(text)}"
            return f"{company_key}|generic|{job['id']}"
        return f"{company_key}|{norm_title(title)}"

    def _is_mergeable_role_key(self, job: dict, rk: str) -> bool:
        return not (job.get("generic_candidate") and rk.endswith(f"|generic|{job['id']}"))

    # -------------------------------------------------------- one record per vacancy
    @staticmethod
    def _source_date(src):
        """When a listing first went up. A 'last updated' stamp is not a posting date, so first sight stands in."""
        seen, posted = parse_iso(src.get("first_seen")), parse_iso(src.get("posted_at"))
        if posted and src.get("precision") != "updated":
            return min(posted, seen) if seen else posted
        return seen or posted

    @classmethod
    def _requisitions(cls, job, platform=None):
        """[(date, source id)] for listings whose id names a vacancy, oldest first."""
        found = [(cls._source_date(s), sid) for sid, s in (job.get("sources") or {}).items()
                 if s.get("platform") not in LISTING_PLATFORMS and platform in (None, s.get("platform"))]
        return sorted((d, sid) for d, sid in found if d)

    def _vacancy_start(self, job):
        dated = self._requisitions(job) or sorted(
            (self._source_date(s), sid) for sid, s in (job.get("sources") or {}).items() if self._source_date(s))
        return dated[0][0] if dated else parse_iso(job.get("first_seen")) or self.started

    def _pick_vacancy(self, candidates, date, platform):
        """Which of several records with one employer and title a new listing belongs to; None means a new vacancy."""
        jobs = self.archive["jobs"]
        if platform not in LISTING_PLATFORMS:
            # A second requisition id on the same portal, posted well apart from the first, is a different vacancy.
            candidates = [k for k in candidates if not self._requisitions(jobs[k], platform)
                          or any(abs(date - d) <= SAME_BATCH for d, _ in self._requisitions(jobs[k], platform))]
            return min(candidates, key=lambda k: abs(date - self._vacancy_start(jobs[k]))) if candidates else None
        # An advert follows its vacancy: attach it to the latest one already open when the advert appeared.
        order = sorted(candidates, key=lambda k: self._vacancy_start(jobs[k]))
        opened = [k for k in order if self._vacancy_start(jobs[k]) <= date + timedelta(hours=48)]
        return (opened or order[:1])[-1]

    def _move_sources(self, old, new, sids):
        """Hand listings from one record to another and rebuild the facts that depend on them."""
        if not sids:
            return
        old.pop("apply_url", None)  # it may lead to the vacancy being moved; the listing link is used until the next read
        for sid in sids:
            new["sources"][sid] = old["sources"].pop(sid)
        for job in (old, new):
            srcs = job["sources"].values()
            job["first_seen"] = min((s["first_seen"] for s in srcs if s.get("first_seen")), default=job.get("first_seen"))
            job["last_seen"] = max((s["last_seen"] for s in srcs if s.get("last_seen")), default=job.get("last_seen"))
            places = [s["location"] for s in srcs if s.get("location")]
            if places and len(places) == len(job["sources"]):
                job["locations"] = list(dict.fromkeys(places))
            job["reposted"] = False
            self._mark_cross_source_reposts(job)
            self._pick_best_location(job)

    def _adverts_after(self, job, start):
        """Listings on LinkedIn and Naukri that went up once a vacancy opened at `start`, unless the record's own opened later still."""
        own = self._requisitions(job)
        until = own[0][0] if own and own[0][0] > start else None
        slack, found = timedelta(hours=48), []
        for sid, src in job["sources"].items():
            date = self._source_date(src) if src.get("platform") in LISTING_PLATFORMS else None
            if date and date >= start - slack and not (until and date >= until - slack):
                found.append(sid)
        return found

    def split_vacancies(self):
        """Separate records that earlier versions merged although the employer had opened a new requisition."""
        jobs, made = self.archive["jobs"], 0
        for key in list(jobs):
            job = jobs[key]
            if job.get("generic_candidate") or not self.scorer.role_fit(job.get("title", ""))[0]:
                continue
            platforms = {s["platform"] for s in job["sources"].values()} - LISTING_PLATFORMS
            rounds = []
            for platform in platforms:
                groups = []
                for date, sid in self._requisitions(job, platform):
                    if groups and date - groups[-1][-1][0] <= SAME_BATCH:
                        groups[-1].append((date, sid))
                    else:
                        groups.append([(date, sid)])
                if len(groups) > len(rounds):
                    rounds = groups
            for group in reversed(rounds[1:]):
                start, vacancy = group[0]
                new_key = stable_id(self.base_role_key(job), vacancy)
                if new_key in jobs:
                    continue
                new = {k: job[k] for k in ("title", "company", "company_raw", "location", "assume_india") if k in job}
                new.update(id=new_key, vacancy=vacancy, alt_ids=[], locations=list(job.get("locations") or []), sources={})
                self._move_sources(job, new, [sid for _, sid in group] + self._adverts_after(job, start))
                jobs[new_key] = new
                if key in self.touched:
                    self.touched.add(new_key)
                made += 1
        return made

    @staticmethod
    def _merge_locations(target: dict, extra_locs):
        existing = list(target.get("locations") or ([target["location"]] if target.get("location") else []))
        seen = {loc.strip().lower() for loc in existing if loc and loc.strip()}
        for loc in extra_locs or []:
            s = (loc or "").strip()
            if s and s.lower() not in seen:
                existing.append(s)
                seen.add(s.lower())
        target["locations"] = existing

    def _pick_best_location(self, target: dict):
        locs = target.get("locations") or ([target["location"]] if target.get("location") else [])
        if not locs:
            return
        assume_india = bool(target.get("assume_india", False))
        current = target.get("location") or ""
        best = current if current in locs else locs[0]
        best_pts = self.scorer.locate(best, assume_india)["points"]
        for loc in locs:
            pts = self.scorer.locate(loc, assume_india)["points"]
            if pts > best_pts:
                best, best_pts = loc, pts
        target["location"] = best

    @staticmethod
    def _mark_cross_source_reposts(job: dict):
        li_dates = [parse_iso(s.get("posted_at")) for s in job.get("sources", {}).values() if s.get("platform") == "linkedin" and s.get("posted_at")]
        li_dates = [d for d in li_dates if d]
        other_dates = [parse_iso(s.get("posted_at")) for s in job.get("sources", {}).values() if s.get("platform") != "linkedin" and s.get("posted_at")]
        other_dates = [d for d in other_dates if d]
        if len(li_dates) >= 2 and (max(li_dates) - min(li_dates)) > timedelta(hours=24):
            job["reposted"] = True
        if li_dates and other_dates and (min(li_dates) - min(other_dates)) > timedelta(days=14):
            job["reposted"] = True

    def _merge_job_into(self, target: dict, other: dict):
        alt = set(target.get("alt_ids") or [])
        alt.add(other["id"])
        alt.update(other.get("alt_ids") or [])
        alt.discard(target["id"])
        target["alt_ids"] = sorted(alt)

        t_sources = target.setdefault("sources", {})
        for sid, src in (other.get("sources") or {}).items():
            if sid not in t_sources:
                t_sources[sid] = dict(src)
                if "via" in src:
                    t_sources[sid]["via"] = list(src["via"])
            else:
                cur = t_sources[sid]
                if src.get("first_seen") and (not cur.get("first_seen") or src["first_seen"] < cur["first_seen"]):
                    cur["first_seen"] = src["first_seen"]
                if src.get("last_seen") and (not cur.get("last_seen") or src["last_seen"] > cur["last_seen"]):
                    cur["last_seen"] = src["last_seen"]
                cur_via = list(cur.get("via") or [])
                for v in src.get("via") or []:
                    if v not in cur_via:
                        cur_via.append(v)
                cur["via"] = cur_via
                if src.get("via_run") and (not cur.get("via_run") or src["via_run"] > cur["via_run"]):
                    cur["via_run"] = src["via_run"]
                if src.get("window_hours"):
                    cur["window_hours"] = min(src["window_hours"], cur.get("window_hours") or src["window_hours"])
                if src.get("reposted"):
                    cur["reposted"] = True
                cur_dt, src_dt = parse_iso(cur.get("posted_at")), parse_iso(src.get("posted_at"))
                if src_dt and not cur_dt:
                    for k in ("posted_at", "posted_earliest", "posted_latest", "precision", "posted_text"):
                        if src.get(k) is not None:
                            cur[k] = src[k]
                elif src_dt and cur_dt:
                    if abs(src_dt - cur_dt) > timedelta(hours=12):
                        cur["reposted"] = True
                    if src_dt < cur_dt:
                        for k in ("posted_at", "posted_earliest", "posted_latest", "precision", "posted_text"):
                            if src.get(k) is not None:
                                cur[k] = src[k]
                    elif src_dt == cur_dt and PRECISION_RANK.get(src.get("precision"), -1) > PRECISION_RANK.get(cur.get("precision"), -1):
                        for k in ("posted_at", "posted_earliest", "posted_latest", "precision", "posted_text"):
                            if src.get(k) is not None:
                                cur[k] = src[k]
                if not cur.get("url") and src.get("url"):
                    cur["url"] = src["url"]
                if not cur.get("posted_text") and src.get("posted_text"):
                    cur["posted_text"] = src["posted_text"]

        self._merge_locations(target, other.get("locations") or ([other["location"]] if other.get("location") else []))
        target["assume_india"] = bool(target.get("assume_india") or other.get("assume_india"))
        target["reposted"] = bool(target.get("reposted") or other.get("reposted"))
        target["closed"] = bool(target.get("closed") or other.get("closed"))
        if target.get("generic_candidate") and not other.get("generic_candidate") and self.scorer.role_fit(other.get("title", ""))[0]:
            target["title"] = other["title"]
            target["generic_candidate"] = False
        self._pick_best_location(target)

        if other.get("first_seen") and (not target.get("first_seen") or other["first_seen"] < target["first_seen"]):
            target["first_seen"] = other["first_seen"]
        if other.get("last_seen") and (not target.get("last_seen") or other["last_seen"] > target["last_seen"]):
            target["last_seen"] = other["last_seen"]

        if len(other.get("description") or "") > len(target.get("description") or ""):
            target["description"] = other["description"]
        if len(other.get("excerpt") or "") > len(target.get("excerpt") or ""):
            target["excerpt"] = other["excerpt"]
        if (other.get("desc_chars") or 0) > (target.get("desc_chars") or 0):
            target["desc_chars"] = other["desc_chars"]

        if other.get("skill_hits"):
            t_hits = target.setdefault("skill_hits", {})
            for grp, hits in other["skill_hits"].items():
                cur_hits = list(t_hits.get(grp) or [])
                for h in hits or []:
                    if h not in cur_hits:
                        cur_hits.append(h)
                t_hits[grp] = cur_hits

        for field in ("apply_url", "applicants_n", "applicants_text", "seniority_level", "employment_type",
                      "job_function", "industries", "badge", "detail_at"):
            if target.get(field) in (None, "") and other.get(field) not in (None, ""):
                target[field] = other[field]

        self._mark_cross_source_reposts(target)

    def dedup_archive(self):
        """Collapse multi-city, duplicate-URL, duplicate-source, and identical generic-title clones."""
        jobs = self.archive["jobs"]
        ordered = sorted(jobs.items(), key=lambda kv: (kv[1].get("first_seen") or "", kv[0]))
        kept, by_sid, by_url, by_role, merged_into = {}, {}, {}, {}, {}

        def index_job(jid, job):
            for sid, src in (job.get("sources") or {}).items():
                by_sid[sid] = jid
                nu = self._norm_url(src.get("url"))
                if nu:
                    by_url[nu] = jid
            rk = self.role_key_for(job)
            if self._is_mergeable_role_key(job, rk):
                by_role[rk] = jid

        for key, job in ordered:
            self._merge_locations(job, [])
            job["alt_ids"] = sorted({a for a in (job.get("alt_ids") or []) if a and a != key})
            rk = self.role_key_for(job)
            target_id = None
            for sid in (job.get("sources") or {}):
                if sid in by_sid:
                    target_id = by_sid[sid]
                    break
            if not target_id:
                for src in (job.get("sources") or {}).values():
                    nu = self._norm_url(src.get("url"))
                    if nu and nu in by_url:
                        target_id = by_url[nu]
                        break
            if not target_id and self._is_mergeable_role_key(job, rk) and rk in by_role:
                target_id = by_role[rk]

            if target_id and target_id != key:
                target = kept[target_id]
                self._merge_job_into(target, job)
                merged_into[key] = target_id
                index_job(target_id, target)
            else:
                self._pick_best_location(job)
                self._mark_cross_source_reposts(job)
                kept[key] = job
                index_job(key, job)

        self.archive["jobs"] = kept
        if merged_into:
            self.touched = {merged_into.get(k, k) for k in self.touched if merged_into.get(k, k) in kept}
        return len(merged_into)

    def merge(self):
        """Cross-platform dedup. LinkedIn is the source of truth for posting time, a requisition id for identity."""
        self.dedup_archive()
        self.split_vacancies()
        jobs, now = self.archive["jobs"], iso(self.started)
        by_sid, by_url, by_role = {}, {}, {}
        for jid, existing in jobs.items():
            for sid, src in (existing.get("sources") or {}).items():
                by_sid[sid] = jid
                nu = self._norm_url(src.get("url"))
                if nu:
                    by_url[nu] = jid
            if self._is_mergeable_role_key(existing, self.role_key_for(existing)):
                by_role.setdefault(self.base_role_key(existing), []).append(jid)

        touched = set()
        skipped = 0
        for obs in self.observations:
            emp = self.scorer.match_employer(obs["company"])
            generic = False
            if not self.scorer.role_fit(obs["title"])[0]:
                # A bare grade title from an employer-restricted credit-risk search is kept for a description read;
                # anything else with no credit, risk or analytics signal in the title is never archived.
                generic = bool(obs.get("targeted") and emp and self.scorer.is_generic_title(obs["title"]))
                if not generic:
                    skipped += 1
                    continue
            company_key = emp["id"] if emp else norm_company(obs["company"])
            sid = f"{obs['platform']}:{obs['job_id']}"
            nu = self._norm_url(obs.get("url"))
            rk = f"{company_key}|generic|{obs['job_id']}" if generic else f"{company_key}|{norm_title(obs['title'])}"
            listed = obs["seen_at"]
            if obs["estimate"] and obs["estimate"][3] != "updated":
                listed = min(obs["estimate"][0], listed)

            key = by_sid.get(sid) or (by_url.get(nu) if nu else None)
            siblings = [] if key or generic else by_role.get(rk, [])
            if siblings:
                key = self._pick_vacancy(siblings, listed, obs["platform"])
            if key is None:
                # Listing ids go into the record id: a title reused years later must not inherit an old record's marks.
                key = stable_id(company_key, "generic", obs["job_id"]) if generic else stable_id(rk, sid)
                job = jobs[key] = {
                    "id": key, "title": obs["title"], "company": emp["name"] if emp else obs["company"],
                    "company_raw": obs["company"], "location": obs["location"],
                    "locations": [obs["location"]] if obs.get("location") else [],
                    "alt_ids": [], "first_seen": now, "sources": {},
                }
                if siblings:
                    job["vacancy"] = sid
                    for other in siblings:
                        self._move_sources(jobs[other], job, self._adverts_after(jobs[other], listed))
                    for moved, src in job["sources"].items():
                        by_sid[moved] = by_url[self._norm_url(src.get("url"))] = key
                if not generic:
                    by_role.setdefault(rk, []).append(key)
            else:
                job = jobs[key]
            touched.add(key)
            if generic:
                job["generic_candidate"] = True
            job["last_seen"] = now
            job["assume_india"] = job.get("assume_india") or obs["assume_india"]
            src = job["sources"].setdefault(sid, {"platform": obs["platform"], "job_id": obs["job_id"], "url": obs["url"],
                                                  "first_seen": now, "via": []})
            if src.get("via_run") != now:
                # the queries listed against a source are the ones that returned it in the latest scan that saw it
                src["via"], src["via_run"] = [], now
            src["last_seen"] = now
            src["url"] = obs["url"]
            if obs.get("location"):
                src["location"] = obs["location"]
            if not (obs["via"].startswith("alert:") and src.get("posted_text")):
                src["posted_text"] = obs.get("posted_text") or obs.get("posted_date") or obs.get("posted_iso") or ""
            if obs["via"] not in src["via"]:
                src["via"].append(obs["via"])
            if obs.get("window"):
                src["window_hours"] = min(obs["window"], src.get("window_hours") or obs["window"])
            if obs["estimate"]:
                self.update_posted(src, obs["estimate"])
            if obs.get("years"):
                job["years_hint"] = list(obs["years"])
            self._merge_locations(job, [obs.get("location")])
            if obs["platform"] == "linkedin":
                job["title"] = obs["title"]
                if obs.get("badge"):
                    job["badge"] = obs["badge"]
                if emp and obs.get("company_slug"):
                    self.archive["learned"].setdefault(emp["id"], {})["linkedin_slug"] = obs["company_slug"]
            self._pick_best_location(job)
            if obs.get("apply_url"):
                job["apply_url"] = obs["apply_url"]
            if obs.get("description") and len(obs["description"]) > max(job.get("desc_chars", 0), len(job.get("description") or "")):
                job["description"] = obs["description"]
            self._mark_cross_source_reposts(job)

            by_sid[sid] = key
            if nu:
                by_url[nu] = key
        self.funnel["irrelevant_titles"] = skipped
        self.touched = touched
        return touched

    def compact(self):
        """Keep keyword hits, requirements and an excerpt, not full descriptions, so the archive stays small."""
        for job in self.archive["jobs"].values():
            desc = job.get("description") or ""
            if len(desc) >= 200:
                job["skill_hits"] = self.scorer.skills(job["title"] + "\n" + desc)[1]
                job["desc_chars"], job["excerpt"] = len(desc), desc[:700]
                job["req"] = requirements.extract(desc, self.req_terms)
                self.__dict__.setdefault("full_text", {})[job["id"]] = desc
                del job["description"]

    @staticmethod
    def update_posted(src, estimate):
        posted, earliest, latest, precision = estimate
        old = parse_iso(src.get("posted_at"))
        if old and precision == "alert":
            return
        if old and src.get("precision") != "alert":  # an alert email only says the role was open by then
            inside = (earliest is None or old >= earliest - timedelta(minutes=5)) and old <= latest + timedelta(minutes=5)
            if inside and PRECISION_RANK.get(src.get("precision"), -1) >= PRECISION_RANK.get(precision, -1):
                return  # the earlier, finer reading still agrees with what the source shows now
            if not inside and latest > old + timedelta(hours=12):
                src["reposted"] = True  # source now shows it as newer than first recorded
        src.update(posted_at=iso(posted), posted_earliest=iso(earliest), posted_latest=iso(latest), precision=precision)

    def best_posted(self, job):
        """LinkedIn first (earliest when reposted >24h apart), then the finest-grained other source."""
        dated = [s for s in job["sources"].values() if s.get("posted_at")]
        if not dated:
            return None
        li = [s for s in dated if s["platform"] == "linkedin"]
        if li:
            li_dts = [parse_iso(s["posted_at"]) for s in li if parse_iso(s["posted_at"])]
            if len(li_dts) >= 2 and (max(li_dts) - min(li_dts)) > timedelta(hours=24):
                return sorted(li, key=lambda s: (s["posted_at"], -PRECISION_RANK.get(s.get("precision"), -1)))[0]
            return sorted(li, key=lambda s: (PRECISION_RANK.get(s.get("precision"), -1), s["posted_at"]), reverse=True)[0]
        return sorted(dated, key=lambda s: (PRECISION_RANK.get(s.get("precision"), -1), s["posted_at"]), reverse=True)[0]

    # ------------------------------------------------------------ enrich
    def enrich(self, budget):
        """Read LinkedIn descriptions for the most promising unread roles."""
        candidates = []
        # Roles seen in this run, plus recent ones from earlier runs that were published on their title alone.
        recent = self.windows["secondary_hours"]
        for key, job in self.archive["jobs"].items():
            if key not in self.touched:
                seen = self.best_posted(job)
                if not seen or age_hours(parse_iso(seen["posted_at"]), self.started) > recent:
                    continue
            if job.get("closed") or len(job.get("description") or "") >= 200:
                continue
            # Read on an earlier version, which kept no requirements: worth one more read, after everything unread.
            again = bool(job.get("skill_hits")) and job.get("req") is None and not job.get("req_tried")
            if not again and (job.get("detail_at") or job.get("skill_hits") or job.get("detail_tries", 0) >= 3):
                continue
            listings = [s for s in job["sources"].values() if s["platform"] == "linkedin"]
            if not listings:
                continue
            li = max(listings, key=lambda s: s.get("posted_at") or "")
            best = self.best_posted(job)
            age = age_hours(parse_iso(best["posted_at"]), self.started) if best else None
            probe = self.scorer.score(dict(job), age)
            stale = age is None or age > self.windows["primary_hours"]
            if probe["excluded"] == "pending_description":
                candidates.append((again, stale, -40, key, li["job_id"]))
                continue
            if not probe["score"] or probe["excluded"] in ("non_india", "junior", "other_risk", "engineering", "operations", "junior_grade", "irrelevant"):
                continue
            if probe["score"]["role"] < 20:
                continue
            candidates.append((again, stale, -probe["score"]["base"], key, li["job_id"]))
        candidates.sort()
        limit = max(0, self.args.max_details - self.details["read"])
        read = failed = 0
        for again, _, _, key, job_id in candidates[:limit]:
            if budget.spent or self.guard.aborted:
                break
            detail = self.guard.run(lambda job_id=job_id: linkedin.fetch_detail(self.li_http, job_id), budget)
            if detail is None:
                failed += 1
                continue
            job = self.archive["jobs"][key]
            if again:
                job["req_tried"] = True
            if not detail:  # LinkedIn answered without a job page: not a read, so try again on a later scan
                job["detail_tries"] = job.get("detail_tries", 0) + 1
                failed += 1
                continue
            job["detail_at"] = iso(now_utc())
            for field in DETAIL_FIELDS:
                if detail.get(field) not in (None, ""):
                    job[field] = detail[field][:8000] if field == "description" else detail[field]
            src = job["sources"][f"linkedin:{job_id}"]
            if detail.get("reposted"):
                src["reposted"] = True
            if src.get("precision") == "alert" and relative_bounds(detail.get("posted_text")):
                seen_at = now_utc()
                self.update_posted(src, posted_estimate(seen_at, relative_bounds(detail["posted_text"])))
                src["posted_text"] = detail["posted_text"]
            read += 1
        self.details["read"] += read
        self.details["failed"] += failed
        self.details["unread"] = max(0, sum(not c[0] for c in candidates) - sum(not c[0] for c in candidates[:read + failed]))
        return dict(self.details)

    def enrich_ats(self, budget, max_items=40):
        """Fetch full ATS job descriptions for unread high-potential ATS roles."""
        by_name = {e["name"].lower(): e.get("ats") or {} for e in self.employers["employers"]}
        candidates = []
        recent = self.windows["secondary_hours"]
        for key, job in self.archive["jobs"].items():
            if key not in self.touched:
                seen = self.best_posted(job)
                if not seen or age_hours(parse_iso(seen["posted_at"]), self.started) > recent:
                    continue
            if job.get("closed") or len(job.get("description") or "") >= 200 or job.get("skill_hits"):
                continue
            if job.get("ats_detail_tries", 0) >= 2:
                continue
            ats_srcs = [s for s in job["sources"].values() if s["platform"] not in ("linkedin", "naukri", "adzuna", "iimjobs", "hirist", "indeed", "efinancialcareers", "glassdoor", "foundit") and s.get("url")]
            if not ats_srcs:
                continue
            best = self.best_posted(job)
            age = age_hours(parse_iso(best["posted_at"]), self.started) if best else None
            probe = self.scorer.score(dict(job), age)
            if probe["excluded"] not in (None, "pending_description", "below_threshold"):
                continue
            if probe["excluded"] != "pending_description" and (not probe["score"] or probe["score"]["role"] < 20):
                continue
            src = ats_srcs[0]
            candidates.append((probe["excluded"] != "pending_description", -(probe["score"]["base"] if probe["score"] else 40), key, src))
        candidates.sort(key=lambda x: (x[0], x[1]))
        http = Http(min_gap=0.25, max_gap=0.55, timeout=15)
        read = failed = 0
        for _, _, key, src in candidates[:max_items]:
            if budget.spent:
                break
            job = self.archive["jobs"][key]
            emp_ats = by_name.get((job.get("company") or "").lower())
            detail = ats.fetch_detail(http, src.get("url", ""), src["platform"], src.get("job_id", ""), emp_ats)
            if not detail:
                job["ats_detail_tries"] = job.get("ats_detail_tries", 0) + 1
                failed += 1
                continue
            job["description"] = detail["description"][:8000]
            job["ats_detail_at"] = iso(now_utc())
            read += 1
        self.ats_details["read"] += read
        self.ats_details["failed"] += failed
        self.ats_details["unread"] = max(0, len(candidates) - (read + failed))
        return dict(self.ats_details)

    # ------------------------------------------------------------ publish
    def publish(self, finished=True):
        now = now_utc()
        self.compact()
        self.dedup_archive()
        self.split_vacancies()
        jobs = self.archive["jobs"]
        cutoff = now - timedelta(days=self.windows["retain_days"])
        for key in [k for k, j in jobs.items() if (parse_iso(j.get("last_seen")) or now) < cutoff]:
            del jobs[key]
        out, dropped = [], 0
        for job in jobs.values():
            self._mark_cross_source_reposts(job)
            best = self.best_posted(job)
            posted = parse_iso(best["posted_at"]) if best else None
            all_dates = [parse_iso(s.get("posted_at")) for s in job["sources"].values() if s.get("posted_at")]
            all_dates = [d for d in all_dates if d]
            earliest_all = min(all_dates) if all_dates else None
            original_posted_at = iso(earliest_all) if (posted and earliest_all and (posted - earliest_all) > timedelta(hours=24)) else None
            score_input = dict(job)
            if job.get("locations"):
                score_input["location"] = " ; ".join(job["locations"])
            scored = self.scorer.score(score_input, age_hours(posted, now))
            if not scored["score"]:
                dropped += 1
                continue
            if scored["excluded"] and scored["score"]["role"] < 30:
                dropped += 1
                continue
            platforms = sorted({s["platform"] for s in job["sources"].values()})
            ats_only = "linkedin" not in platforms and "naukri" not in platforms
            source_keys = {v for s in job["sources"].values() for v in s["via"] if v.startswith("ats:")}
            new_to_source = any(
                (self.archive["sources"].get(k, {}).get("first_ok") or "") < job["first_seen"] for k in source_keys
            )
            out.append({
                "id": job["id"], "role_key": self.role_key_for(job), "alt_ids": sorted(set(job.get("alt_ids") or [])), "vacancy": job.get("vacancy"),
                "title": job["title"], "company": job["company"],
                "company_raw": job.get("company_raw") if job.get("company_raw") != job["company"] else None,
                "employer_id": scored["employer_id"], "category": scored["category"], "tier": scored["tier"],
                "location": job["location"], "city": scored["city"], "cities": scored["cities"], "city_group": scored["city_group"],
                "posted_at": best["posted_at"] if best else None, "original_posted_at": original_posted_at,
                "posted_earliest": best.get("posted_earliest") if best else None,
                "posted_latest": best.get("posted_latest") if best else None, "precision": best.get("precision") if best else None,
                "posted_source": best["platform"] if best else None, "posted_text": best.get("posted_text") if best else None,
                "first_seen": job["first_seen"], "last_seen": job["last_seen"], "in_latest_scan": job["id"] in getattr(self, "touched", set()),
                "platforms": platforms, "ats_only": ats_only, "new_to_source": new_to_source,
                "reposted": bool(job.get("reposted") or any(s.get("reposted") for s in job["sources"].values())),
                "sources": [{"platform": s["platform"], "url": s["url"], "posted_text": s.get("posted_text"), "via": s["via"]}
                            for s in job["sources"].values()],
                "apply_url": job.get("apply_url"), "applicants_text": job.get("applicants_text"), "applicants_n": job.get("applicants_n"),
                "badge": job.get("badge"), "seniority_level": job.get("seniority_level"), "employment_type": job.get("employment_type"),
                "closed": bool(job.get("closed")), "excerpt": job.get("excerpt") or (job.get("description") or "")[:700],
                "desc_chars": job.get("desc_chars") or len(job.get("description") or ""),
                "req": job.get("req") or requirements.from_years(job.get("years_hint")),
                "score": scored["score"], "matched": scored["matched"], "excluded": scored["excluded"], "band": scored["band"],
            })
        out.sort(key=lambda j: (j["excluded"] is not None, bool(j["reposted"]), -(j["score"]["total"]), j["posted_at"] or ""))
        primary, secondary = self.windows["primary_hours"], self.windows["secondary_hours"]

        def within(job, hours):
            posted = parse_iso(job["posted_at"])
            return posted is not None and age_hours(posted, now) <= hours

        qualified = [j for j in out if not j["excluded"] and not j["closed"]]
        q30, q72 = [j for j in qualified if within(j, primary)], [j for j in qualified if within(j, secondary)]
        if finished:
            for field, roles in (("qualified_primary", q30), ("qualified_secondary", q72)):
                for status in self.ats_status.values():
                    if status.get("listings_read"):
                        status[field] = 0
                for job in roles:
                    if not job["in_latest_scan"]:
                        continue
                    keys = {v[4:] for s in jobs[job["id"]]["sources"].values()
                            if s.get("via_run") == iso(self.started) for v in s["via"] if v.startswith("ats:")}
                    for key in keys:
                        status = self.ats_status.get(key, {})
                        if status.get("listings_read"):
                            status[field] += 1
        self.funnel.update(
            observations=len(self.observations) if finished else self.funnel.get("observations", 0), roles_in_archive=len(jobs), published=len(out), dropped_low_relevance=dropped,
            qualified_total=len(qualified), qualified_primary=len(q30), qualified_secondary=len(q72),
            tier1_primary=sum(1 for j in q30 if j["band"] == "Tier 1"), tier2_primary=sum(1 for j in q30 if j["band"] == "Tier 2"),
            tier3_primary=sum(1 for j in q30 if j["band"] == "Tier 3"),
        )
        li_queries = [q for q in self.queries if q["kind"] in ("company", "skill")]
        li_ok = sum(1 for q in li_queries if q.get("state") == "ok")
        ats_ok = sum(1 for s in self.ats_status.values() if s["state"] == "ok")
        if finished:  # an offline rescore must preserve the original source counters
            self.sources.setdefault("linkedin", {}).update(
                queries=len(li_queries), ok=li_ok, capped=sum(1 for q in li_queries if q.get("capped")),
                stopped_on_429=sum(1 for q in li_queries if q.get("stopped_on_429")),
                throttle_events=self.guard.events + self.li_http.throttle_events + self.li_throttle_offset,
                aborted=self.guard.aborted or self.li_aborted_override,
                requests=self.li_http.requests + self.li_req_offset,
                state="not_run" if not li_queries else "ok" if li_ok == len(li_queries) else "partial" if li_ok else "failed",
            )
        self.sources["ats"] = {
            "configured": len(self.ats_status), "ok": ats_ok,
            "details": dict(self.ats_details),
            "state": "not_run" if not self.ats_status else "ok" if ats_ok == len(self.ats_status) else "partial" if ats_ok else "failed",
        }
        keys = {self.ok_key(q) for q in li_queries}
        run_id = os.environ.get("GITHUB_RUN_ID")
        repo = os.environ.get("GITHUB_REPOSITORY")
        status = {
            "schema": 1, "state": "complete" if finished else "running", "started": iso(self.started), "finished": iso(now) if finished else None,
            "duration_seconds": round((now - self.started).total_seconds()), "trigger": os.environ.get("SCAN_TRIGGER") or os.environ.get("GITHUB_EVENT_NAME") or "local",
            "run_id": run_id, "run_url": f"https://github.com/{repo}/actions/runs/{run_id}" if run_id and repo else None,
            "phases": [{k: v for k, v in p.items() if not k.startswith("_")} for p in self.phases],
            "sources": self.sources, "funnel": self.funnel, "queries": self.queries, "ats": self.ats_status,
            "li_ok": {k: v for k, v in self.archive["li_ok"].items() if k in keys},
            "coverage_note": "Counts reflect what public, logged-out sources returned to this runner. A failed, capped or blocked source is a gap, not zero vacancies.",
        }
        if finished:
            self.archive["history"] = (self.archive["history"] + [{
                "started": status["started"], "duration_seconds": status["duration_seconds"], "trigger": status["trigger"],
                "qualified_primary": len(q30), "qualified_secondary": len(q72), "linkedin_ok": li_ok, "linkedin_queries": len(li_queries),
                "ats_ok": ats_ok, "observations": len(self.observations),
            }])[-45:]
        status["history"] = self.archive["history"]
        save_json(DATA / "jobs.json", {"generated_at": iso(now), "scan_started": iso(self.started), "jobs": out})
        save_descriptions(DATA / "descriptions.json", out, self.__dict__.get("full_text", {}))
        save_json(DATA / "status.json", status, indent=1)
        save_json(DATA / "config.json", self.site_config())
        save_json(ARCHIVE, self.archive)
        from .digest import write_digest
        write_digest(out, status, self.scoring, now)
        return status

    def site_config(self):
        learned = self.archive.get("learned", {})
        employers = []
        for emp in self.employers["employers"]:
            entry = {k: emp.get(k) for k in ("n", "id", "name", "category", "tier", "focus", "conditional", "query", "careers_url", "same_as", "note")}
            entry["ats_type"] = (emp.get("ats") or {}).get("type")
            known = learned.get(emp.get("same_as") or emp["id"], {})
            entry["linkedin_slug"] = known.get("linkedin_slug")
            entry["linkedin_ids"] = [h["id"] for h in known.get("linkedin_ids") or []]
            terms = self.search["linkedin"]["company_terms"]
            entry["linkedin_keywords"] = linkedin.or_terms(terms) if entry["linkedin_ids"] else linkedin.company_keywords(emp["query"], terms)
            employers.append(entry)
        return {"categories": self.employers["categories"], "tiers": self.employers["tiers"], "employers": employers,
                "scoring": self.scoring, "search": self.search}

    @staticmethod
    def _serialize_obs(obs):
        out = dict(obs)
        if isinstance(out.get("seen_at"), datetime):
            out["seen_at"] = iso(out["seen_at"])
        est = out.get("estimate")
        if est and isinstance(est, (list, tuple)):
            out["estimate"] = [iso(x) if isinstance(x, datetime) else x for x in est]
        return out

    @staticmethod
    def _deserialize_obs(obs):
        out = dict(obs)
        if isinstance(out.get("seen_at"), str):
            out["seen_at"] = parse_iso(out["seen_at"]) or now_utc()
        est = out.get("estimate")
        if est and isinstance(est, (list, tuple)) and len(est) == 4:
            out["estimate"] = (
                parse_iso(est[0]) if isinstance(est[0], str) else est[0],
                parse_iso(est[1]) if isinstance(est[1], str) else est[1],
                parse_iso(est[2]) if isinstance(est[2], str) else est[2],
                est[3],
            )
        return out

    def _attach_enriched_to_observations(self):
        by_sid = {}
        for job in self.archive["jobs"].values():
            for sid in (job.get("sources") or {}):
                by_sid[sid] = job
        for obs in self.observations:
            sid = f"{obs['platform']}:{obs['job_id']}"
            job = by_sid.get(sid)
            if not job:
                continue
            for field in ("description", "seniority_level", "employment_type", "job_function", "industries",
                          "applicants_text", "applicants_n", "apply_url"):
                if job.get(field) not in (None, "") and not obs.get(field):
                    obs[field] = job[field]

    def _run_shard(self, shard: str, out_path: Path):
        args = self.args
        company, skill = self.linkedin_queries()
        li_budget = Budget(args.linkedin_minutes * 60)
        detail_budget = Budget(args.detail_minutes * 60)
        learned_out = {}
        adzuna_status = None
        ats_extra = None

        if shard in ("li_skills_a", "li_skills_b"):
            subset = skill[0::2] if shard == "li_skills_a" else skill[1::2]
            p1 = self.phase(1, f"LinkedIn skill searches ({shard})")
            with li_budget:
                done = self.run_linkedin(subset, li_budget)
            self.close(p1, "ok" if done == len(subset) else "partial" if done else "failed",
                       queries=len(subset), completed=done, **self.search_counts(len(subset)))
            p1b = self.phase("1b", f"Descriptions ({shard})")
            self.merge()
            with detail_budget:
                detail = dict(self.enrich(detail_budget))
            self.close(p1b, "ok" if not detail["failed"] and not detail["unread"] else "partial", **detail)
            self._attach_enriched_to_observations()
        elif shard == "companies_ats":
            p2 = self.phase(2, "LinkedIn company scans")
            ready = self.prepare_companies(company)
            with li_budget:
                done = self.run_linkedin(ready, li_budget)
            waiting = sum(q["mode"] == "keyword" for q in company)
            self.close(p2, "ok" if done == len(company) else "partial" if done else "failed",
                       queries=len(ready), completed=done, company_filter=len(company) - waiting,
                       no_company_id=waiting, **self.search_counts(len(ready)))
            with li_budget, Budget(min(90, li_budget.left)) as lookup_budget:
                self.refresh_company_ids(company, lookup_budget)
            learned_out = self.archive.get("learned", {})

            p4 = self.phase(4, "Career-portal (ATS) checks")
            with Budget(args.ats_minutes * 60) as ats_budget:
                ats_extra = self.run_ats(ats_budget) or {}
            ok = sum(1 for s in self.ats_status.values() if s["state"] == "ok")
            self.close(p4, "ok" if ok == len(self.ats_status) else "partial" if ok else "failed",
                       portals=len(self.ats_status), responded=ok, **ats_extra)

            p4b = self.phase("4b", "ATS descriptions")
            self.merge()
            with Budget(300) as ats_detail_budget:
                ats_detail = dict(self.enrich_ats(ats_detail_budget))
            self.close(p4b, "ok" if not ats_detail["failed"] else "partial", **ats_detail)
            self._attach_enriched_to_observations()

            ad_rows, adzuna_status = adzuna.scan(Http(min_gap=0.4, max_gap=0.8, timeout=15), self.search["ats"]["search_terms"])
            seen_at = now_utc()
            for row in ad_rows:
                est = row.pop("estimate", None)
                self.observe(row, seen_at, est, "adzuna", assume_india=True)

        payload = {
            "schema": 1,
            "shard": shard,
            "started": iso(self.started),
            "finished": iso(now_utc()),
            "observations": [self._serialize_obs(o) for o in self.observations],
            "queries": self.queries,
            "ats_status": self.ats_status,
            "ats_extra": ats_extra,
            "li_ok": self.archive.get("li_ok", {}),
            "learned": learned_out,
            "phases": [{k: v for k, v in p.items() if not k.startswith("_")} for p in self.phases],
            "li_stats": {
                "requests": self.li_http.requests,
                "throttle_events": self.guard.events + self.li_http.throttle_events,
                "aborted": self.guard.aborted,
                "details": dict(self.details),
                "ats_details": dict(self.ats_details),
            },
            "adzuna_status": adzuna_status,
        }
        save_json(out_path, payload)
        print(f"Wrote shard {shard} to {out_path} ({len(self.observations)} observations, {len(self.queries)} queries)", flush=True)

    def _merge_shards(self, shard_dir: Path):
        files = sorted(Path(shard_dir).glob("*.json"))
        if not files:
            raise RuntimeError(f"No shard JSON files found in {shard_dir}")
        for path in files:
            data = load_json(path)
            if not isinstance(data, dict):
                continue
            for o in data.get("observations") or []:
                self.observations.append(self._deserialize_obs(o))
            self.queries.extend(data.get("queries") or [])
            self.ats_status.update(data.get("ats_status") or {})
            for k, v in (data.get("li_ok") or {}).items():
                if not self.archive["li_ok"].get(k) or v > self.archive["li_ok"][k]:
                    self.archive["li_ok"][k] = v
            for emp_id, entry in (data.get("learned") or {}).items():
                cur = self.archive["learned"].setdefault(emp_id, {})
                if entry.get("ids_at") and (not cur.get("ids_at") or entry["ids_at"] > cur["ids_at"]):
                    cur.update(entry)
                elif entry.get("linkedin_slug") and not cur.get("linkedin_slug"):
                    cur["linkedin_slug"] = entry["linkedin_slug"]
            self.phases.extend(data.get("phases") or [])
            ls = data.get("li_stats") or {}
            self.li_req_offset += int(ls.get("requests") or 0)
            self.li_throttle_offset += int(ls.get("throttle_events") or 0)
            self.li_aborted_override = self.li_aborted_override or bool(ls.get("aborted"))
            for field in ("read", "failed", "unread"):
                self.details[field] += int((ls.get("details") or {}).get(field) or 0)
                self.ats_details[field] += int((ls.get("ats_details") or {}).get(field) or 0)
            if data.get("adzuna_status"):
                self.sources["adzuna"] = data["adzuna_status"]

        seen_at = now_utc()
        alert_rows, alert_status = alerts.read(seen_at, self.windows["secondary_hours"])
        alerts.count_naukri(self.archive, alert_rows, alert_status, seen_at)
        for row in alert_rows:
            self.observe(row, seen_at, row.pop("estimate"), "alert:" + row["platform"], assume_india=True)
        self.sources["alerts"] = alert_status
        if self.search.get("naukri", {}).get("direct_scrape", False):
            rows, nk = naukri.canary(Http(min_gap=1, max_gap=2))
            for row in rows:
                bounds = row.pop("_bounds", None)
                self.observe(row, seen_at, posted_estimate(seen_at, bounds, 24), "naukri", assume_india=True)
            self.sources["naukri"] = nk
        else:
            self.sources["naukri"] = {"state": "disabled", "note": "Direct scrape disabled; covered by job alert emails."}

        p5 = self.phase(5, "Deduplication, enrichment and ranking")
        touched = self.merge()
        with Budget(180) as detail_budget:
            detail = self.enrich(detail_budget)
        with Budget(120) as ats_detail_budget:
            self.enrich_ats(ats_detail_budget, max_items=25)
        self.sources.setdefault("linkedin", {})["details"] = detail
        self.sources["linkedin"]["no_company_id"] = sum(1 for q in self.queries if q.get("kind") == "company" and q.get("mode") == "keyword")
        self.close(p5, "ok" if not detail["failed"] and not detail["unread"] else "partial", unique_roles=len(touched), descriptions=detail, ats_descriptions=dict(self.ats_details))

        p6 = self.phase(6, "Scoring, top-10 digest and publication")
        self.close(p6, "ok")
        status = self.publish()
        print("\nFunnel:", status["funnel"], flush=True)

    # ------------------------------------------------------------ run
    def run(self):
        args = self.args
        if getattr(args, "shard", None):
            if not getattr(args, "shard_out", None):
                raise RuntimeError("--shard-out is required with --shard")
            self._run_shard(args.shard, Path(args.shard_out))
            return
        if getattr(args, "merge_shards", None):
            self._merge_shards(Path(args.merge_shards))
            return
        if args.init or args.rescore:
            self.touched = set()
            status = load_json(DATA / "status.json")
            if args.rescore and status and status.get("state") == "complete":
                self.phases, self.queries, self.ats_status = status.get("phases", []), status.get("queries", []), status.get("ats", {})
                self.sources, self.funnel = status.get("sources", {}), status.get("funnel", {})
                self.started = parse_iso(status.get("started")) or self.started
                self.guard.events = self.sources.get("linkedin", {}).get("throttle_events", 0)
                self.touched = {j["id"] for j in (load_json(DATA / "jobs.json", {}) or {}).get("jobs", []) if j.get("in_latest_scan")}
                self.publish_rescore(status)
            else:
                save_json(DATA / "config.json", self.site_config())
                if not (DATA / "status.json").exists():
                    save_json(DATA / "status.json", {"schema": 1, "state": "never_run", "history": []}, indent=1)
                    save_json(DATA / "jobs.json", {"generated_at": None, "jobs": []})
            return

        company, skill = self.linkedin_queries()
        li_budget = Budget(args.linkedin_minutes * 60)
        detail_budget = Budget(args.detail_minutes * 60)
        ats_only = bool(getattr(args, "ats_only", False))

        if not ats_only:
            seen_at = now_utc()
            alert_rows, alert_status = alerts.read(seen_at, self.windows["secondary_hours"])
            alerts.count_naukri(self.archive, alert_rows, alert_status, seen_at)
            for row in alert_rows:
                self.observe(row, seen_at, row.pop("estimate"), "alert:" + row["platform"], assume_india=True)

            p1 = self.phase(1, "LinkedIn skill searches")
            with li_budget:
                done = self.run_linkedin(skill, li_budget)
            self.close(p1, "ok" if done == len(skill) else "partial" if done else "failed", queries=len(skill), completed=done,
                       **self.search_counts(len(skill)))

            # Descriptions decide the score, so they are read before company scans can use up LinkedIn's patience.
            p1b = self.phase("1b", "Descriptions of the roles found so far")
            self.merge()
            with detail_budget:
                detail = dict(self.enrich(detail_budget))
            self.close(p1b, "ok" if not detail["failed"] and not detail["unread"] else "partial", **detail)

            p2 = self.phase(2, "LinkedIn company scans")
            ready = self.prepare_companies(company)
            with li_budget:
                done = self.run_linkedin(ready, li_budget)
            waiting = sum(q["mode"] == "keyword" for q in company)
            self.close(p2, "ok" if done == len(company) else "partial" if done else "failed", queries=len(ready), completed=done,
                       company_filter=len(company) - waiting, no_company_id=waiting, **self.search_counts(len(ready)))

            p3 = self.phase(3, "Naukri.com and job alert emails")
            if self.search.get("naukri", {}).get("direct_scrape", False):
                rows, nk = naukri.canary(Http(min_gap=1, max_gap=2))
                seen_at = now_utc()
                for row in rows:
                    bounds = row.pop("_bounds", None)
                    self.observe(row, seen_at, posted_estimate(seen_at, bounds, 24), "naukri", assume_india=True)
            else:
                nk = {"state": "disabled", "note": "Direct scrape disabled; covered by job alert emails."}
            ad_rows, ad_status = adzuna.scan(Http(min_gap=0.4, max_gap=0.8, timeout=15), self.search["ats"]["search_terms"])
            seen_at = now_utc()
            for row in ad_rows:
                est = row.pop("estimate", None)
                self.observe(row, seen_at, est, "adzuna", assume_india=True)
            self.sources["naukri"], self.sources["alerts"], self.sources["adzuna"] = nk, alert_status, ad_status
            self.close(p3, "ok" if "ok" in (nk["state"], alert_status["state"], ad_status["state"]) else "manual",
                       naukri_search=nk["state"], alerts=alert_status["state"], alert_roles=len(alert_rows), adzuna=ad_status["state"])

        p4 = self.phase(4, "Career-portal (ATS) checks")
        with Budget(args.ats_minutes * 60) as ats_budget:
            extra = self.run_ats(ats_budget) or {}
        ok = sum(1 for s in self.ats_status.values() if s["state"] == "ok")
        self.close(p4, "ok" if ok == len(self.ats_status) else "partial" if ok else "failed", portals=len(self.ats_status), responded=ok, **extra)

        p5 = self.phase(5, "Deduplication, enrichment and ranking")
        touched = self.merge()
        if ats_only:
            detail = dict(self.details)
            self.sources["linkedin"] = {"details": detail, "id_refresh": {"attempted": 0, "refreshed": 0}}
        else:
            with detail_budget:
                detail = self.enrich(detail_budget)
            with li_budget, Budget(min(90, li_budget.left)) as lookup_budget:
                refresh = self.refresh_company_ids(company, lookup_budget)
            self.sources["linkedin"] = {"details": detail, "id_refresh": refresh, "no_company_id": waiting}
        with Budget(300) as ats_detail_budget:
            ats_detail = self.enrich_ats(ats_detail_budget)
        self.close(p5, "ok" if not detail["failed"] and not detail["unread"] else "partial", unique_roles=len(touched), descriptions=detail, ats_descriptions=ats_detail)

        p6 = self.phase(6, "Scoring, top-10 digest and publication")
        self.close(p6, "ok")
        status = self.publish()
        print("\nFunnel:", status["funnel"], flush=True)

    def publish_rescore(self, previous):
        status = self.publish(finished=False)
        for field in ("state", "finished", "duration_seconds", "trigger", "run_id", "run_url"):
            status[field] = previous.get(field)
        status["rescored_at"] = iso(now_utc())
        save_json(DATA / "status.json", status, indent=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--init", action="store_true", help="write site config and an empty state without scanning")
    parser.add_argument("--rescore", action="store_true", help="re-apply scoring to the archive without any network calls")
    parser.add_argument("--max-queries", type=int, default=0, help="limit queries per phase (smoke test")
    parser.add_argument("--max-details", type=int, default=int(os.environ.get("MAX_DETAILS", 220)))
    parser.add_argument("--ats-only", action="store_true", help="skip LinkedIn and Naukri; run only career-portal (ATS) checks")
    parser.add_argument("--shard", choices=("li_skills_a", "li_skills_b", "companies_ats"), help="run one parallel scan shard")
    parser.add_argument("--shard-out", type=Path, help="output JSON path for --shard")
    parser.add_argument("--merge-shards", type=Path, help="directory of shard JSON files to merge and publish")
    parser.add_argument("--linkedin-minutes", type=float, default=float(os.environ.get("LINKEDIN_MINUTES", 40)))
    parser.add_argument("--detail-minutes", type=float, default=float(os.environ.get("DETAIL_MINUTES", 15)))
    parser.add_argument("--ats-minutes", type=float, default=float(os.environ.get("ATS_MINUTES", 12)))
    # Ignored. A run that began on the earlier four-job workflow still passes it when its last job loads this version.
    parser.add_argument("--linkedin-shards-in", help=argparse.SUPPRESS)
    args = parser.parse_args()
    Scan(args).run()


if __name__ == "__main__":
    main()
