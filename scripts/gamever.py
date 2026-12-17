import os
import re
import time
from datetime import date, datetime, timedelta

import cachedb

UPDATES_URL = "https://pesdb.net/efootball/updates/"
CHECK_MINUTES = float(os.environ.get("EFOOTBALL_PESDB_VERSION_CHECK_MINUTES", "60"))
REFRESH_WEEKDAY = 3
NS = "pesdb_version"
_memo = {}

_RELEASE_RE = re.compile(r'<article class="update-release-card">(.*?)</article>', re.S)
_VERSION_RE = re.compile(r"<h2>\s*Version\s+([^<\s]+)\s*</h2>")
_DATE_RE = re.compile(r'<time datetime="(\d{4}-\d{2}-\d{2})"')


def parse_versions(html):
    out = []
    for block in _RELEASE_RE.findall(html or ""):
        v, d = _VERSION_RE.search(block), _DATE_RE.search(block)
        if v and d:
            out.append({"version": v.group(1), "date": d.group(1)})
    return out


def _cf():
    import cardfetch
    return cardfetch


def _get(url):
    _cf()._pace(_cf().LIST_MIN_INTERVAL)
    return _cf()._fetch(url)


def versions():
    if "versions" in _memo:
        return _memo["versions"]
    hit = cachedb.get(NS, "updates") or {}
    if hit.get("versions") and time.time() - hit.get("checked", 0) < CHECK_MINUTES * 60:
        _memo["versions"] = hit["versions"]
        return hit["versions"]
    found = []
    try:
        found = parse_versions(_get(UPDATES_URL))
    except _cf().Unavailable as exc:
        _cf()._progress(f"updates page unavailable ({exc}); using the last known game version")
    if found:
        old = (hit.get("versions") or [{}])[0].get("version")
        note = "" if old in (None, found[0]["version"]) else f" (was {old}: cached lists and ratings refetched)"
        _cf()._progress(f"updates page: game data {found[0]['version']}, {found[0]['date']}{note}")
        cachedb.put(NS, "updates", {"versions": found, "checked": time.time()})
    _memo["versions"] = found or hit.get("versions") or []
    return _memo["versions"]


def current():
    vs = versions()
    return vs[0] if vs else None


def tag():
    cur = current()
    return cur["version"] if cur else None


def _version_before(day):
    for v in versions():
        if v["date"] < day:
            return v["version"]
    return None


def entry_version(entry):
    if not entry:
        return None
    if entry.get("gv"):
        return entry["gv"]
    day = entry.get("t")
    if not day and entry.get("fetched_at"):
        day = date.fromtimestamp(entry["fetched_at"]).isoformat()
    return _version_before(day) if day else None


def weekly_cutoff(now=None):
    today = date.fromtimestamp(time.time() if now is None else now)
    day = today - timedelta(days=(today.weekday() - REFRESH_WEEKDAY) % 7)
    return datetime.combine(day, datetime.min.time()).timestamp()


def list_fresh(entry, fallback_seconds):
    if entry.get("fetched_at", 0) < weekly_cutoff():
        return False
    cur = current()
    if not cur:
        return time.time() - entry.get("fetched_at", 0) < fallback_seconds
    return entry_version(entry) == cur["version"]


def card_due(entry):
    cur = current()
    if not cur:
        return None
    return entry_version(entry) != cur["version"]
