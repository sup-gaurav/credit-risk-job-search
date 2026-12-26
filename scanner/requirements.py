"""What a posting asks for: years of experience, must-have skills and nice-to-have skills.

Runs on the full description before the scanner drops it. Results are read from the wording,
so they are a guide for sorting and tailoring, never a reason to hide a role.
"""
from __future__ import annotations

import re

_YEARS = re.compile(r"(?<![\d.,])(\d{1,2})\)?\s*(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*(\d{1,2})\)?\s*\+?\s*)?(?:\+\s*)?(?:years?|yrs?)\b", re.I)
_ABOUT_CANDIDATE = re.compile(r"experience\b|\bexp\b|expertise|relevant|hands.on|background|track record|post.?qualification", re.I)
_ABOUT_COMPANY = re.compile(r"\b(our|we|company|firm|founded|heritage|history|serving|last|past|next|over the|age)\b[^.\n]{0,25}$", re.I)
_NICE = re.compile(r"preferred|preferabl|good.to.have|nice.to.have|\ba plus\b|\bplus\s*[.)]?$|advantage|desirable|\bdesired\b|\bbonus\b|added asset", re.I)
_MUST = re.compile(r"\bmust\b|required|mandatory|essential|minimum|at least|proficien|hands.on|expertise|"
                   r"(strong|solid|sound|deep|good|proven|excellent|in.depth|working) [\w ,/&-]{0,40}(knowledge|understanding|experience|skills?|command|background)|"
                   r"experience (in|with|of|on|using)|knowledge of|familiar", re.I)
_HEAD_NICE = re.compile(r"preferred|good.to.have|nice.to.have|desired|desirable|bonus|plus points", re.I)
_HEAD_MUST = re.compile(r"requirement|qualification|must.have|required|mandatory|essential|skills|experience|what you.{0,8}(need|bring)|"
                        r"who you are|looking for|you have|eligibility|candidate profile", re.I)
_HEAD_OTHER = re.compile(r"responsibilit|about|what you.{0,8}do|role|benefit|we offer|duties|overview|summary|why join|accountabilit|purpose|description", re.I)


def compile_terms(scoring: dict):
    """[(label, pattern)] from the scored skills plus the unscored ones listed for requirements only."""
    terms = {}
    for group in scoring["skills"].values():
        if isinstance(group, dict):
            terms.update(group.get("terms") or {})
    terms.update((scoring.get("requirements") or {}).get("extra_terms") or {})
    return [(label, re.compile(pattern, re.I)) for label, pattern in terms.items()]


def years(text: str):
    """(min, max) years of experience asked for, or (None, None). The largest minimum is the overall requirement."""
    best = (None, None)
    for hit in _YEARS.finditer(text or ""):
        low, high = int(hit.group(1)), int(hit.group(2)) if hit.group(2) else None
        line_start = text.rfind("\n", 0, hit.start()) + 1
        line_end = text.find("\n", hit.end())
        before = text[max(line_start, hit.start() - 60):hit.start()]
        after = text[hit.end():min(line_end if line_end >= 0 else len(text), hit.end() + 90)]
        after = re.split(r"[.!?]\s", after)[0]  # "...for 25 years. We create experiences" is about the company
        if not _ABOUT_CANDIDATE.search(before + " " + after) or _ABOUT_COMPANY.search(before):
            continue
        if not 1 <= low <= 20 or (high is not None and not low <= high <= 35):
            continue
        if best[0] is None or low > best[0]:
            best = (low, high)
    return best


def extract(text: str, terms) -> dict:
    must, nice, section = [], [], ""
    for raw in re.split(r"\n+|(?<=[.;])\s+(?=[A-Z])", text or ""):
        line = raw.strip(" \t•*-–·")
        if not line:
            continue
        if len(line) <= 70 and (line.endswith(":") or len(line.split()) <= 6):
            head = "nice" if _HEAD_NICE.search(line) else "must" if _HEAD_MUST.search(line) else "other" if _HEAD_OTHER.search(line) else None
            if head:
                section = head
        kind = "nice" if _NICE.search(line) else "must" if _MUST.search(line) or section == "must" else section
        if kind not in ("must", "nice"):
            continue
        bucket = must if kind == "must" else nice
        bucket.extend(label for label, rx in terms if rx.search(line) and label not in bucket)
    low, high = years(text)
    return {"years_min": low, "years_max": high, "must": must, "nice": [n for n in nice if n not in must]}


def from_years(hint):
    """Requirements known only as an experience range, as Naukri alerts state it."""
    return {"years_min": hint[0], "years_max": hint[1], "must": [], "nice": []} if hint else None
