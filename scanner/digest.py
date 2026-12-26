"""Phase 6 alert: top-10 list with direct apply links, as Markdown and JSON."""
from __future__ import annotations

from datetime import timedelta, timezone

from .common import DATA, age_hours, parse_iso, save_json

IST = timezone(timedelta(hours=5, minutes=30))


def _age(hours, precision=None):
    if hours is None:
        return "age unknown"
    if precision == "alert":
        return f"job alert {round(hours)}h ago"  # the email gives no posting date
    if (precision == "day" and hours >= 20) or hours >= 48:
        return f"{max(1, int(hours // 24))}d ago"  # day-level sources are quoted in days, as they state it
    return f"{round(hours)}h ago"


def write_digest(jobs, status, scoring, now):
    windows = scoring["windows"]
    live = [j for j in jobs if not j["excluded"] and not j["closed"] and j["posted_at"]]
    for job in live:
        job["_age"] = age_hours(parse_iso(job["posted_at"]), now)
    primary = [j for j in live if j["_age"] <= windows["primary_hours"]]
    picks, window = primary, windows["primary_hours"]
    if len(primary) < windows["secondary_trigger_below"]:
        extra = [j for j in live if windows["primary_hours"] < j["_age"] <= windows["secondary_hours"]]
        picks, window = primary + extra, windows["secondary_hours"]
    ranked = sorted(picks, key=lambda j: (bool(j.get("reposted")), -j["score"]["total"], j["_age"]))
    seen_roles, deduped = set(), []
    for j in ranked:
        rk = j.get("role_key") or j["id"]
        if rk in seen_roles:
            continue
        seen_roles.add(rk)
        deduped.append(j)
        if len(deduped) >= 10:
            break
    picks = deduped
    stamp = now.astimezone(IST).strftime("%d %b %Y, %H:%M IST")

    # Tier breakdown for the primary window
    t1 = sum(1 for j in primary if j.get("band") == "Tier 1")
    t2 = sum(1 for j in primary if j.get("band") == "Tier 2")
    t3 = sum(1 for j in primary if j.get("band") == "Tier 3")
    tier_note = f"Tier 1: {t1} · Tier 2: {t2} · Tier 3: {t3}" if primary else "No qualified roles in primary window"

    lines = [f"# Top {len(picks)} credit risk roles", "", f"Scan finished {stamp}. Window: last {window} hours. "
             f"{len(primary)} roles cleared the threshold in the last {windows['primary_hours']} hours. {tier_note}.", ""]
    if not picks:
        lines.append("No role cleared the threshold in this window. Check source coverage on the dashboard before treating this as a quiet day.")
    for rank, job in enumerate(picks, 1):
        verified = len(job["platforms"]) >= 2 or (job["_age"] < windows["verified_single_platform_hours"] and job.get("precision") != "alert")
        req = job.get("req") or {}
        asks = f" · asks {req['years_min']}{'-' + str(req['years_max']) if req.get('years_max') else '+'} yrs" if req.get("years_min") is not None else ""
        fresh = "verified fresh" if verified and job["_age"] <= windows["primary_hours"] else "fresh, single source" if job["_age"] <= windows["primary_hours"] else "recent"
        link = job.get("apply_url") or job["sources"][0]["url"]
        listing = next((s["url"] for s in job["sources"] if s["platform"] == "linkedin"), job["sources"][0]["url"])
        band_label = f" · {job['band']}" if job.get("band") else ""
        lines += [
            f"{rank}. **{job['title']}** · {job['company']} · {job['city']}",
            f"   Score {job['score']['total']}{band_label} · {_age(job['_age'], job.get('precision'))} · {fresh}{asks}"
            + (f" · {job['applicants_text']}" if job.get("applicants_text") else ""),
            f"   [Apply]({link}) · [Listing]({listing})",
        ]
    li = status["sources"].get("linkedin", {})
    lines += ["", f"Coverage: LinkedIn {li.get('ok', 0)}/{li.get('queries', 0)} queries answered, "
              f"career portals {status['sources'].get('ats', {}).get('ok', 0)}/{status['sources'].get('ats', {}).get('configured', 0)}, "
              f"job alert emails {status['sources'].get('alerts', {}).get('state', 'not run').replace('_', ' ')}."]
    for job in live:
        job.pop("_age", None)
    (DATA / "digest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    save_json(DATA / "digest.json", {"generated_at": status.get("finished") or status.get("started"), "window_hours": window, "ids": [j["id"] for j in picks],
                                     "tier1": t1, "tier2": t2, "tier3": t3, "primary_count": len(primary)})
