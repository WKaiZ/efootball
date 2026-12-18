import asyncio
import atexit
import json
import os
import re
import sys
import time
from datetime import date
from functools import lru_cache
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import cachedb
import cardfetch
import clubs
import efhub
import identity
from jersey_fetch import run as jf_run
from jersey_fetch import transfermarkt as jf_tm
from jersey_fetch.transfermarkt import PROFILE_URL, TM_LAST, TM_MIN_INTERVAL, Blocked, tm_pace, tm_pace_sync
from jersey_fetch import discovery
from jersey_fetch.discovery import get_transfermarkt_id
from jersey_fetch.names import (
    nation_labels_equivalent,
    normalize_name,
    player_name_alias_variants,
)
from jersey_fetch.players_file import country_display_name, position_search_phrase
from jersey_fetch.constants import MANUAL_ID_OVERRIDES
from jersey_fetch.storage import (
    get_manual_override,
    get_no_page_override,
    init_db,
    load_jersey_entries_for_player,
    merge_jersey_entries,
    store_jersey_entries,
    strip_seeded_head_entries,
)

CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"
CLUB_TTL_DAYS = int(os.environ.get("EFOOTBALL_TM_CLUB_TTL_DAYS", "30"))
SQUAD_URL = "https://www.transfermarkt.com/-/kader/verein/{cid}/plus/1"
SQUAD_PAGE_LIMIT = 2

NUMBERS, NO_NUMBERS, NO_ID, UNRESOLVED = "numbers", "no_numbers", "no_id", "unresolved"
NOT_FOUND_STATUS = "not_found"

STATS = {"tm_id_searches": 0, "tm_scrapes": 0, "tm_club_fetches": 0, "tm_quick_searches": 0, "tm_history_fetches": 0,
         "espn_searches": 0, "tm_club_searches": 0, "tm_squad_pages": 0, "tm_roster_pages": 0, "tm_api": 0,
         "cache_hits": 0, "override_hits": 0, "tm_rows_reused": 0, "invalidated": 0, "run_memo_hits": 0}
HISTORY_URL = jf_tm.TMAPI_BASE + "/transfer/history/player/{pid}"
ROSTER_HOW = "Transfermarkt national squad"
ROSTER_NAME_HEIGHT = 3
OVERRIDE_AGE_GAP = 10
TWIN_HOW = "twin of card"
TRUSTED_HOW = ("manual override", "get_transfermarkt_id", "pes.db", "quick search", "name+club web search",
               "ESPN search", "Transfermarkt squad page", ROSTER_HOW, TWIN_HOW)
NOT_FOUND = "Transfermarkt id not found yet"
REJECT_RETRY_DAYS = int(os.environ.get("EFOOTBALL_TM_REJECT_RETRY_DAYS", "7"))
NOT_FOUND_RETRY_DAYS = int(os.environ.get("EFOOTBALL_TM_NOTFOUND_RETRY_DAYS", "14"))
ROSTER_TTL_DAYS = int(os.environ.get("EFOOTBALL_TM_ROSTER_TTL_DAYS", "14"))
NATION_TTL_DAYS = 365
TMAPI_MIN_INTERVAL = 1.0
RUN_MISSES = {}
PID_NUMBERS = {}
QUICK_FACTS = {}
QUICK_TTL_DAYS = int(os.environ.get("EFOOTBALL_TM_QUICK_TTL_DAYS", "14"))
PROGRESS = None


def _progress(text):
    if PROGRESS:
        PROGRESS("tm", text)


class ClubLookupFailed(Exception):
    pass


_TWIN_RE = re.compile(re.escape(TWIN_HOW) + r" #(\d+)")


_TWIN_NAME_RE = re.compile(re.escape(TWIN_HOW) + r" #(\d+) '([^']*)'")


def shares_name(a, b):
    return bool(_name_words(a) & _name_words(b) or _sound_words(a) & _sound_words(b))


def unrelated_names(card_id, name, twin_id, twin_name):
    cache = efhub.load_cache()
    if efhub.data_only(cache.get(str(card_id))) or efhub.data_only(cache.get(str(twin_id))):
        return False
    return not shares_name(name, twin_name)


def stale_twin(card_id, entry):
    m = _TWIN_RE.match((entry or {}).get("how") or "")
    if not m:
        return False
    cache = efhub.load_cache()
    mine, twin = cache.get(str(card_id)) or {}, cache.get(m.group(1)) or {}
    if clubs.club_clash(mine.get("club"), twin.get("club")):
        return True
    named = _TWIN_NAME_RE.match(entry.get("how") or "")
    return bool(named) and unrelated_names(card_id, entry.get("name") or "", named.group(1), named.group(2))


def load_cache():
    return {cid: e for cid, e in cachedb.standard_tm_all().items() if not stale_twin(cid, e)}


def load_entry(card_id):
    entry = cachedb.standard_tm_get(card_id)
    return None if stale_twin(card_id, entry) else entry


def _age_days(day):
    try:
        return (date.today() - date.fromisoformat(day or "")).days
    except ValueError:
        return None


def _entry_valid(entry):
    if entry.get("status") == NO_ID or not entry.get("how", "").startswith(TRUSTED_HOW):
        return False
    if entry.get("status") == NOT_FOUND_STATUS:
        age = _age_days(entry.get("t"))
        return age is not None and age < NOT_FOUND_RETRY_DAYS
    if entry.get("club_rejected"):
        if (entry.get("note") or "").startswith("club mismatch:"):
            return False
        try:
            return (date.today() - date.fromisoformat(entry.get("t", ""))).days < REJECT_RETRY_DAYS
        except ValueError:
            return False
    return entry.get("note") != "from pes.db"


def prune_stale_cache():
    cache = load_cache()
    efhub_cache = efhub.load_cache()
    removed = sorted(cid for cid, e in cache.items()
                     if not _entry_valid(e) or efhub.data_only(efhub_cache.get(str(cid))))
    if removed:
        cachedb.standard_tm_delete(removed)
        STATS["invalidated"] += len(removed)
    return removed


def clear_nation(country):
    key = normalize_name(country)
    removed = [cid for cid, e in load_cache().items() if e.get("nation") == key]
    if removed:
        cachedb.standard_tm_delete(removed)
    return len(removed)


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def name_candidates(country, card):
    names = [card["name"]]
    prefix = f"{country}|"
    for key, entry in (_load_json(CARD_CACHE_PATH).get("cards") or {}).items():
        if key.startswith(prefix) and str(entry.get("id")) == str(card["id"]):
            names.append(key.split("|")[1])
    for file_name, pesdb_name in (_load_json(CARD_NAMES_PATH).get(country) or {}).items():
        if cardfetch.norm(pesdb_name) == cardfetch.norm(card["name"]):
            names.append(file_name)
    out = []
    for n in names:
        for v in [normalize_name(n), *sorted(player_name_alias_variants(country, n))]:
            if v and v not in out:
                out.append(v)
    return out


def resolve_override(country, card, names):
    pos = card["pos"]
    for n in names:
        o = get_manual_override(country, n, position=pos)
        if o:
            return o["player_id"], f"manual override (jersey_fetch) for '{n}'"
    return None, None


def _unless_overridden(country, card, hit):
    o = get_manual_override(country, card["name"], position=card["pos"])
    if hit and o and str(o["player_id"]) != str(hit.get("tm_id") or ""):
        return None
    return hit


def no_page_entry(country, card):
    table = MANUAL_ID_OVERRIDES.get(normalize_name(country)) or {}
    if not any(isinstance(o, dict) and "player_id" in o and not o["player_id"] for o in table.values()):
        return None
    for n in name_candidates(country, card):
        o = get_no_page_override(country, n, position=card["pos"])
        if o:
            espn = f" (ESPN player {o['espn_id']})" if o.get("espn_id") else ""
            return {"nation": country, "name": card["name"], "pos": card["pos"], "status": NO_NUMBERS,
                    "how": f"manual override for '{n}'",
                    "note": f"no Transfermarkt page{espn}, so no national-team numbers",
                    "t": date.today().isoformat()}
    return None


def _split_seeds(conn, pid, label):
    entries = load_jersey_entries_for_player(conn, pid)
    tm_rows = strip_seeded_head_entries(entries, label)
    return entries[:len(entries) - len(tm_rows)], tm_rows


def tm_numbers(conn, pid, label):
    _seeds, tm_rows = _split_seeds(conn, pid, label)
    nums = {str(e["number"]) for e in tm_rows if nation_labels_equivalent(e.get("country"), label)}
    return sorted(nums, key=int)


def _snapshot(conn, pid):
    player = conn.execute("SELECT name FROM players WHERE player_id = ?", (str(pid),)).fetchone()
    jersey = conn.execute(
        "SELECT idx, season, country, number FROM jersey WHERE player_id = ? ORDER BY idx",
        (str(pid),),
    ).fetchall()
    return player, jersey


def _restore(conn, pid, snap):
    player, jersey = snap
    with conn:
        conn.execute("DELETE FROM jersey WHERE player_id = ?", (str(pid),))
        conn.execute("DELETE FROM players WHERE player_id = ?", (str(pid),))
        if player:
            conn.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (str(pid), player[0]))
        conn.executemany(
            "INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, ?, ?, ?, ?)",
            [(str(pid), *row) for row in jersey],
        )


def profile_removed(html):
    return bool(re.search(r"<title>\s*Most valuable players\b", html or ""))


def parse_tm_club(html):
    html = html or ""
    m = re.search(r'class="data-header__club"[^>]*>(.*?)</span>', html, re.S)
    if not m:
        clubless = "data-header__headline-wrapper" in html and "data-header__club" not in html
        return "" if clubless or profile_removed(html) else None
    a = re.search(r'<a[^>]*\btitle="([^"]+)"', m.group(1))
    text = unescape(a.group(1) if a else re.sub(r"<[^>]+>", " ", m.group(1))).strip()
    return re.sub(r"\s+", " ", text)


def _text(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def clean_loan(text):
    head = re.split(r'["<>]', text or "")[0]
    head = re.sub(r"\s+until\s.*$", "", head, flags=re.I)
    return re.sub(r"\s+", " ", head).strip() or None


def loan_parent(pid):
    return clean_loan((club_entry(pid) or {}).get("loan_from"))


def parse_tm_profile(html):
    club = parse_tm_club(html)
    if club is None:
        return None
    info = {"club": club, "profile": True}
    loan = re.search(r"On loan from:?(.{0,800}?)</(?:span|div|li)>\s*(?:<span|<br|</)", html, re.S | re.I)
    if loan:
        a = re.search(r'\btitle="([^"]+)"', loan.group(1)) or re.search(r'\balt="([^"]+)"', loan.group(1))
        parent = clean_loan(unescape(a.group(1)) if a else _text(loan.group(1)))
        if parent:
            info["loan_from"] = parent
    head = re.search(r'class="data-header__headline-wrapper"[^>]*>(.*?)</h1>', html, re.S)
    if head:
        name = _text(re.sub(r'<span class="data-header__shirt-number".*?</span>', " ", head.group(1), flags=re.S))
        if name:
            info["name"] = name
    born = re.search(r'itemprop="birthDate"[^>]*>(.*?)</span>', html, re.S)
    if born:
        m = re.search(r"\((\d{1,2})\)", _text(born.group(1)))
        if m:
            info["age"] = int(m.group(1))
    tall = re.search(r'itemprop="height"[^>]*>(.*?)</span>', html, re.S)
    if tall:
        m = re.search(r"(\d)[,.](\d{2})", _text(tall.group(1)))
        if m:
            info["height"] = int(m.group(1)) * 100 + int(m.group(2))
    role = re.search(r'class="data-header__label">\s*Position:\s*<span[^>]*>(.*?)</span>', html, re.S)
    if role and _text(role.group(1)):
        info["pos"] = _text(role.group(1))
    full = re.search(r"(?:Full name|Name in home country):\s*</span>\s*<span[^>]*>(.*?)</span>", html, re.S)
    if full and _text(full.group(1)):
        info["full_name"] = _text(full.group(1))
    return info


def club_entry(pid):
    return cachedb.tm_club_get(pid)


def _fresh(day):
    try:
        return (date.today() - date.fromisoformat(day or "")).days < CLUB_TTL_DAYS
    except ValueError:
        return False


PROFILE_KEYS = ("loan_from", "name", "full_name", "age", "height", "pos")


def _save_club(pid, club, info=None):
    old = club_entry(pid) or {}
    entry = {"club": club or "", "t": date.today().isoformat()}
    if info and info.get("profile"):
        entry["profile"] = True
    if info:
        entry.update({k: v for k, v in info.items() if k in PROFILE_KEYS and v})
    else:
        entry.update({k: old[k] for k in PROFILE_KEYS if k != "loan_from" and old.get(k)})
    if old.get("history") is not None and _fresh(old.get("history_t")):
        entry["history"], entry["history_t"] = old["history"], old["history_t"]
    cachedb.tm_club_put(pid, entry)


def _save_history(pid, history):
    entry = club_entry(pid) or {"club": "", "t": ""}
    entry["history"], entry["history_t"] = history, date.today().isoformat()
    cachedb.tm_club_put(pid, entry)


def cached_history(pid):
    hit = club_entry(pid) or {}
    return hit["history"] if hit.get("history") is not None and _fresh(hit.get("history_t")) else None


def parse_history(data):
    rows = []
    for item in ((data or {}).get("history") or {}).get("terminated") or []:
        src = item.get("transferSource") or {}
        day = str((item.get("details") or {}).get("date") or "")[:10]
        if src.get("clubId") and day:
            rows.append({"club_id": str(src["clubId"]), "left": day,
                         "type": (item.get("typeDetails") or {}).get("type") or ""})
    return rows


def fetch_history_sync(pid):
    cached = cached_history(pid)
    if cached is not None:
        return cached
    tm_pace_sync()
    STATS["tm_history_fetches"] += 1
    _progress(f"transfer history [{pid}]")
    data = jf_tm.try_tmapi_json(HISTORY_URL.format(pid=pid))
    TM_LAST[0] = time.time()
    if data is None:
        return None
    rows = parse_history(data)
    ids = sorted({r["club_id"] for r in rows if clubs.recent_departures([{"club": "x", "left": r["left"]}])})
    names = {}
    if ids:
        tm_pace_sync()
        STATS["tm_history_fetches"] += 1
        names = {cid: c.get("name") or "" for cid, c in jf_tm.fetch_clubs_by_ids(ids).items()}
        TM_LAST[0] = time.time()
        if not names:
            return None
    history = [{"club": names.get(r["club_id"], ""), "club_id": r["club_id"], "left": r["left"],
                "type": r["type"]} for r in rows]
    _save_history(pid, history)
    return history


def club_compare(card_club_name, pid, tm):
    ok, ev = clubs.evidence(card_club_name, tm)
    if ok or clubs.is_unknown(card_club_name) or not str(pid).isdigit():
        return ok, ev
    loan = loan_parent(pid)
    if loan:
        found, why = clubs.evidence_with_history(card_club_name, tm, loan, None)
        if found:
            return found, why
    history = fetch_history_sync(pid)
    if history is None:
        return ok, f"{ev} (transfer history unavailable)"
    found, why = clubs.evidence_with_history(card_club_name, tm, loan, history)
    return (found, why) if found else (ok, ev)


def cached_tm_club(pid):
    hit = club_entry(pid)
    if not hit:
        return None
    try:
        age = (date.today() - date.fromisoformat(hit.get("t", ""))).days
    except ValueError:
        return None
    return hit if age < CLUB_TTL_DAYS else None


def _remember_club(pid, html):
    info = parse_tm_profile(html)
    if info is not None:
        _save_club(pid, info["club"], info)


CLUB_FAILURES = []
CLUB_FAILURE_LIMIT = 3


def _club_from_html(pid, html):
    if html and jf_tm.html_looks_like_waf_challenge(html):
        raise Blocked(f"bot check on Transfermarkt profile page [{pid}]")
    club = parse_tm_club(html)
    if club is None:
        CLUB_FAILURES.append(str(pid))
        if len(CLUB_FAILURES) >= CLUB_FAILURE_LIMIT:
            raise Blocked(f"Transfermarkt club pages failed {len(CLUB_FAILURES)} times in a row "
                          f"({', '.join(CLUB_FAILURES)})")
        raise ClubLookupFailed(f"Transfermarkt club lookup failed for {pid}; not cached")
    CLUB_FAILURES.clear()
    _save_club(pid, club, parse_tm_profile(html))
    return club


async def tm_club(playwright, pid):
    hit = cached_tm_club(pid)
    if hit:
        return hit["club"]
    url = PROFILE_URL.format(pid=pid)
    html = None
    for attempt in range(2):
        await tm_pace(extra=TM_MIN_INTERVAL * attempt)
        STATS["tm_club_fetches"] += 1
        _progress(f"profile page [{pid}]")
        try:
            html = await jf_tm.fetch_transfermarkt_html(playwright, url)
        except Exception:
            html = None
        TM_LAST[0] = time.time()
        if html and (jf_tm.html_looks_like_waf_challenge(html) or parse_tm_club(html) is not None):
            break
    return _club_from_html(pid, html)


def tm_profile_sync(pid):
    hit = cached_tm_club(pid)
    if not hit or not hit.get("profile"):
        _fetch_club_sync(pid)
    return club_entry(pid) or {}


def card_identity(card):
    try:
        return efhub.cached_identity(card["id"], ovr=card.get("ovr"), pos=card.get("pos"))
    except efhub.Blocked:
        raise
    except efhub.EfhubError:
        return None, None


LEARNED = []
AGE_ONLY = "identity by age and name"
IDENTITY = "identity by"


def _note(text):
    if text not in LEARNED:
        LEARNED.append(text)


def vote_alias(card, card_club_name, pid, tm):
    real = [tm, loan_parent(pid)]
    status, text = clubs.vote_alias(card_club_name, card["id"], pid, real)
    if status in ("saved", "conflict", "ambiguous", "pending"):
        _note(text)
    return text


def matched_club(card_club_name, pid, tm):
    known = str(pid).isdigit()
    left = [c for c, _ in clubs.recent_departures(cached_history(pid))] if known else []
    for c in [tm, loan_parent(pid) if known else None, *left]:
        if c and clubs.same_club(card_club_name, c):
            return c
    return tm


def record_club_tie(card, card_club_name, pid, tm):
    if not clubs.made_up(card_club_name) or clubs.alias_for(card_club_name) or not str(pid).isdigit():
        return False
    return clubs.record_club_match(card_club_name, card["id"], pid, matched_club(card_club_name, pid, tm))


def backfill_club_ties():
    added = 0
    for cid, e in load_cache().items():
        how = e.get("how") or ""
        m = re.search(r"(?:^|; )club (.+?) = ([^;]+)", how)
        if not e.get("tm_id") or IDENTITY in how or not m or not clubs.made_up(m.group(1)):
            continue
        tm = re.sub(r" \((?:parent club;|left \d).*\)$", "", m.group(2))
        if clubs.alias_for(m.group(1)):
            continue
        added += clubs.record_club_match(m.group(1), cid, e["tm_id"], tm)
    return added


def _shown(v):
    return "?" if v is None else v


def _sign(a, b, tol):
    return "?" if None in (a, b) else "=" if abs(a - b) <= tol else "!="


@lru_cache(maxsize=1)
def saved_page_positions():
    pages = [*cachedb.all_entries("tm_roster").values(), *cachedb.tm_squad_all().values()]
    return {str(p["pid"]): p["pos"] for page in pages for p in page.get("players") or [] if p.get("pos")}


def known_position(pid):
    pid = str(pid)
    return (ROSTER_FACTS.get(pid) or {}).get("pos") or SQUAD_POSITIONS.get(pid) \
        or saved_page_positions().get(pid) or (club_entry(pid) or {}).get("pos")


def keeper_clash(pos, tm_pos):
    return bool(pos and tm_pos) and (pos == "GK") != (tm_pos.strip().lower() == "goalkeeper")


def identity_facts(card, pid):
    age, height, prof = None, None, {}
    if str(pid).isdigit():
        age, height = card_identity(card)
        seen = ROSTER_FACTS.get(str(pid))
        cached = cached_tm_club(pid) or {}
        if cached.get("profile"):
            prof = cached
        elif seen and seen.get("born"):
            prof = {"age": identity.tm_age(seen["born"]), "height": seen.get("height")}
        elif QUICK_FACTS.get(str(pid)) is not None:
            prof = {"age": QUICK_FACTS[str(pid)]}
        else:
            try:
                prof = tm_profile_sync(pid)
            except ClubLookupFailed:
                prof = {}
    tm_age, tm_height = prof.get("age"), prof.get("height")
    facts = (f"age {_shown(age)} {_sign(age, tm_age, 1)} {_shown(tm_age)}, "
             f"height {_shown(height)} {_sign(height, tm_height, 1)} {_shown(tm_height)}")
    gap = None if None in (height, tm_height) else abs(height - tm_height)
    return clubs.age_matches(age, tm_age), facts, gap


def _known(club):
    return bool(club) and not clubs.is_unknown(club)


def judge(card, card_club_name, pid, tm, strong=True, record=True):
    age_ok, facts, height_gap = identity_facts(card, pid)
    tm_pos = known_position(pid)
    if keeper_clash(card.get("pos"), tm_pos):
        return {"ok": False, "age": None, "club": None, "tie": None,
                "ev": f"position conflict: the card is {card['pos']}, Transfermarkt {pid} is {tm_pos}; {facts}"}
    if age_ok is False:
        _c, club_ev = clubs.evidence(card_club_name, tm)
        return {"ok": False, "age": False, "club": None, "tie": None,
                "ev": f"age conflict: {facts} (Transfermarkt {pid}); {club_ev}"}
    if _known(card_club_name):
        club_ok, club_ev = club_compare(card_club_name, pid, tm)
    else:
        club_ok, club_ev = None, clubs.evidence(card_club_name, tm)[1]
    tie = None
    if club_ok:
        ok, ev = True, f"{club_ev}; {facts}"
    elif not strong:
        ok, ev = (False if club_ok is False else None), f"weak name match needs a club match: {club_ev}; {facts}"
    elif age_ok and club_ok is False and height_gap is not None and height_gap > identity.HEIGHT_TOLERANCE:
        ok, ev = False, f"height conflict with a club mismatch ({facts}); {club_ev}"
    elif age_ok:
        ok, ev = True, f"{AGE_ONLY} ({facts}); {club_ev}"
        if club_ok is False and clubs.made_up(card_club_name):
            tie = clubs.tie_conflict(card_club_name, [tm, loan_parent(pid) if str(pid).isdigit() else None])
            if tie:
                ev += f"; {tie}"
    else:
        ok, ev = club_ok, f"age unknown, club decides: {club_ev}; {facts}"
    j = {"ok": ok, "age": age_ok, "club": club_ok, "tie": tie, "ev": ev}
    if ok and record:
        j["ev"] += record_identity(card, card_club_name, pid, tm, j)
    return j


def record_identity(card, card_club_name, pid, tm, j):
    if not str(pid).isdigit() or not _known(card_club_name):
        return ""
    if j["club"]:
        record_club_tie(card, card_club_name, pid, tm)
        return ""
    if j["club"] is False and j["age"] and not j["tie"]:
        note = vote_alias(card, card_club_name, pid, tm)
        return f"; {note}" if note else ""
    return ""


def identity_compare(card, card_club_name, pid, tm, record=True, strong=True):
    j = judge(card, card_club_name, pid, tm, strong, record)
    return j["ok"], j["ev"]


def tm_club_sync(pid):
    hit = cached_tm_club(pid)
    if hit:
        return hit["club"]
    club = roster_club(pid)
    if club:
        return club
    return _fetch_club_sync(pid)


def roster_club(pid):
    p = ROSTER_FACTS.get(str(pid))
    if p and p.get("club") and not clubs.is_unknown(p["club"]) and _fresh_days(p.get("seen"), CLUB_TTL_DAYS):
        return p["club"]
    return None


def _fetch_club_sync(pid):
    url = PROFILE_URL.format(pid=pid)
    tm_pace_sync()
    STATS["tm_club_fetches"] += 1
    _progress(f"profile page [{pid}]")
    html = jf_tm.try_transfermarkt_html_curl(url)
    if not html:
        async def browse():
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                try:
                    return await jf_tm.fetch_transfermarkt_html_browser(p, url)
                except Exception:
                    return None
        html = asyncio.run(browse())
    TM_LAST[0] = time.time()
    return _club_from_html(pid, html)


def card_club(card):
    try:
        return efhub.cached_club(card["id"], ovr=card.get("ovr"), pos=card.get("pos"))
    except efhub.Blocked:
        raise
    except efhub.EfhubError:
        return None


def _citizenship(html):
    m = re.search(r'itemprop="nationality"[^>]*>(.*?)</span>', html or "", re.S)
    if not m:
        return []
    return [unescape(t) for t in re.findall(r'<img[^>]*\btitle="([^"]+)"', m.group(1))]


class Session:
    def __init__(self, playwright, conn):
        self.p = playwright
        self.conn = conn
        self._browser = None
        self._page = None

    async def page(self):
        if self._page is None:
            self._browser = await jf_tm.launch_chromium(self.p)
            self._page = await self._browser.new_page()
        return self._page

    async def close(self):
        if self._browser is not None:
            await self._browser.close()


async def _scrape_numbers(session, name, pid, label):
    seen = {}
    real = jf_run.fetch_transfermarkt_rueckennummern_html
    real_cached = jf_run.load_cached_numbers_from_db
    seeds, _tm_rows = _split_seeds(session.conn, pid, label)

    async def recording(playwright, url):
        try:
            seen["html"] = await real(playwright, url)
        except Exception:
            seen["error"] = True
            raise
        return seen["html"]

    await tm_pace()
    jf_run.fetch_transfermarkt_rueckennummern_html = recording
    jf_run.load_cached_numbers_from_db = lambda *a, **k: []
    try:
        await jf_run.fetch_numbers_for_player(
            session.p, name, int(pid), session.conn, expected_nation_label=label
        )
    finally:
        jf_run.fetch_transfermarkt_rueckennummern_html = real
        jf_run.load_cached_numbers_from_db = real_cached
    STATS["tm_scrapes"] += 1
    TM_LAST[0] = time.time()
    if seen.get("html") and not seen.get("error") and not jf_tm.html_looks_like_waf_challenge(seen["html"]):
        _remember_club(pid, seen["html"])
    if seeds and seen.get("html") and not seen.get("error"):
        stored = load_jersey_entries_for_player(session.conn, pid)
        merged = stored
        for seed in reversed(seeds):
            merged = merge_jersey_entries(seed, merged)
        if merged != stored:
            row = session.conn.execute("SELECT name FROM players WHERE player_id = ?", (str(pid),)).fetchone()
            store_jersey_entries(session.conn, pid, row[0] if row else name, merged)
    return seen.get("html"), bool(seen.get("error"))


def _numbers_from_other_cards(pid, label):
    for e in load_cache().values():
        if str(e.get("tm_id")) == str(pid) and e.get("status") == NO_NUMBERS and _entry_valid(e) \
                and nation_labels_equivalent(country_display_name(e.get("nation") or ""), label):
            return NO_NUMBERS, [], e.get("note") or f"no senior national numbers for {label}"
    return None


async def _numbers_for_id(session, card, pid, label, trust_id=False, country=None):
    conn = session.conn
    nums = tm_numbers(conn, pid, label)
    if nums:
        STATS["tm_rows_reused"] += 1
        return NUMBERS, nums, "reused Transfermarkt rows in pes.db"
    memo = PID_NUMBERS.get((str(pid), label)) or _numbers_from_other_cards(pid, label)
    if memo:
        STATS["run_memo_hits"] += 1
        return memo
    if country:
        team = await asyncio.to_thread(nation_team, country)
        career = await asyncio.to_thread(national_career, pid) if team else None
        if career is not None and not any(c["club_id"] == team for c in career):
            result = (NO_NUMBERS, [], f"no senior national numbers for {label} (Transfermarkt national career "
                                      f"has no {label} call-up)")
            PID_NUMBERS[(str(pid), label)] = result
            return result
    result = await _scrape_numbers_for_id(session, card, pid, label)
    if result[0] is not None:
        PID_NUMBERS[(str(pid), label)] = result
    return result


async def _scrape_numbers_for_id(session, card, pid, label):
    conn = session.conn
    snap = _snapshot(conn, pid)
    html, timed_out = await _scrape_numbers(session, card["name"], pid, label)
    if timed_out:
        _restore(conn, pid, snap)
        return None, [], "Transfermarkt page did not load; not cached"
    if html and jf_tm.html_looks_like_waf_challenge(html):
        _restore(conn, pid, snap)
        raise Blocked(f"bot check on Transfermarkt page for {card['name']} [{pid}]")
    countries = sorted({e["country"] for e in _split_seeds(conn, pid, label)[1] if e.get("country")})
    nums = tm_numbers(conn, pid, label)
    if nums:
        return NUMBERS, nums, "scraped from Transfermarkt"
    citizenship = _citizenship(html)
    _restore(conn, pid, snap)
    verified = "citizenship " + ", ".join(citizenship) if citizenship else "nation unverified"
    other = [c for c in countries if not nation_labels_equivalent(label, c)]
    if other:
        verified += f"; national numbers only for {', '.join(other)}"
    if citizenship and not any(nation_labels_equivalent(c, label) for c in citizenship) or other:
        verified += ", nation mismatch accepted"
    return NO_NUMBERS, [], f"no senior national numbers for {label} ({verified})"


NATION_REJECT = re.compile(r"^id \d+ (?:citizenship (.+), not .+|has national numbers only for (.+))$")


def migrate_nation_reject(entry, label):
    m = NATION_REJECT.match(entry.get("note") or "")
    if entry.get("status") != UNRESOLVED or not entry.get("tm_id") or not m:
        return None
    why = f"citizenship {m.group(1)}" if m.group(1) else f"national numbers only for {m.group(2)}"
    return {**entry, "status": NO_NUMBERS, "numbers": [], "club_ok": True,
            "note": f"no senior national numbers for {label} ({why}, nation mismatch accepted)"}


def parse_quick_search(html):
    from bs4 import BeautifulSoup
    out = []
    for table in BeautifulSoup(html or "", "html.parser").select("table.items"):
        for tr in table.select("tbody > tr"):
            link = tr.select_one("td.hauptlink a[href*='/profil/spieler/']")
            if not link:
                continue
            m = re.search(r"/spieler/(\d+)", link.get("href", ""))
            club = tr.select_one("table.inline-table a[href*='/verein/']")
            flags = [img.get("title", "") for img in tr.select("img.flaggenrahmen")]
            centred = [c.get_text(" ", strip=True) for c in tr.find_all("td", recursive=False)
                       if "zentriert" in (c.get("class") or [])]
            age = next((int(t) for t in centred if re.fullmatch(r"\d{1,2}", t)), None)
            if m and not any(r["pid"] == m.group(1) for r in out):
                out.append({"pid": m.group(1), "name": link.get("title") or link.get_text(strip=True),
                            "club": club.get("title", "").strip() if club else "", "nations": flags,
                            "age": age})
    return out


async def quick_search(session, term):
    key = normalize_name(term)
    hit = cachedb.get("tm_quick", key)
    if hit and _fresh_days(hit.get("t"), QUICK_TTL_DAYS):
        results = hit["results"]
    else:
        STATS["tm_quick_searches"] += 1
        html = await jf_tm.fetch_quick_search_html(session.p, term)
        if not html:
            _progress(f"quick search '{term}' failed")
            return None
        results = parse_quick_search(html)
        cachedb.put("tm_quick", key, {"results": results, "t": date.today().isoformat()})
        _progress(f"quick search '{term}': {len(results)} result(s)")
    for r in results:
        if r.get("age") is not None:
            QUICK_FACTS[r["pid"]] = r["age"]
    return results


def quick_terms(names):
    full = [n for n in names if len(n.split()) > 1] or list(names)
    parts = []
    for n in full:
        toks = [t for t in n.split() if len(t) >= 4]
        parts += list(reversed(toks))
    return list(dict.fromkeys(full + parts + [n for n in names if n not in full]))


def _name_fits(names, tm_name, strict):
    for n in names:
        if cardfetch.name_score(n, tm_name) >= 2 or cardfetch.loose_score(n, tm_name) == 3:
            return True
        if not strict and cardfetch.loose_score(n, tm_name) >= 1:
            return True
    return False


def _initial_only(names, tm_name):
    fit = False
    for n in names:
        if cardfetch.loose_score(n, tm_name) == 3:
            return False
        if cardfetch.name_score(n, tm_name) < 2:
            continue
        a, b = cardfetch.norm(n).split(), cardfetch.norm(tm_name).split()
        short, long = (a, b) if len(a) <= len(b) else (b, a)
        if cardfetch._tokens_match(short, long):
            return False
        fit = True
    return fit


def _strong_name(names, tm_name):
    return _name_fits(names, tm_name, True) and not _initial_only(names, tm_name)


def _surname_clash(names, pid, tm_name):
    if len(cardfetch.norm(tm_name).split()) < 2:
        return False
    multi = [w for w in (cardfetch.norm(n).split() for n in names) if len(w) > 1]
    if not multi:
        return False
    words = set(cardfetch.norm(tm_name).split())
    if all(not set(w[1:]) & words for w in multi):
        try:
            full = (tm_profile_sync(pid) or {}).get("full_name")
        except ClubLookupFailed:
            return False
        words |= set(cardfetch.norm(full or "").split())
    return all(not set(w[1:]) & words for w in multi)


def pesdb_candidates(conn, names, label):
    wanted = set(names)
    out = []
    for pid, name in conn.execute("SELECT player_id, name FROM players"):
        if normalize_name(name) in wanted and tm_numbers(conn, pid, label):
            out.append((str(pid), name))
    return out


def _profile_name_fits(names, pid):
    prof = club_entry(pid) or {}
    shown = [n for n in (prof.get("name"), prof.get("full_name")) if n]
    return any(_strong_name(names, n) for n in shown)


async def verify(session, card, pid, strong=True):
    club = card_club(card) or ""
    tm = await tm_club(session.p, pid)
    return await asyncio.to_thread(judge, card, club, pid, tm, strong)


def _verdict(j, pid):
    if j["ok"]:
        return True, j["ev"]
    if j["ok"] is None:
        return None, f"{j['ev']}; Transfermarkt {pid} not verified"
    return False, f"identity mismatch ({pid}): {j['ev']}"


async def verify_club(session, card, pid, strong=True):
    return _verdict(await verify(session, card, pid, strong), pid)


async def override_namesake(session, card, pid):
    try:
        tm = await tm_club(session.p, pid)
        age_ok, facts, gap = await asyncio.to_thread(identity_facts, card, pid)
        club_ok, club_ev = await asyncio.to_thread(club_compare, card_club(card) or "", pid, tm)
    except ClubLookupFailed:
        return None
    if keeper_clash(card["pos"], known_position(pid)):
        return f"position conflict: the card is {card['pos']}, Transfermarkt {pid} is {known_position(pid)}"
    if club_ok is False and (age_ok is False or (gap or 0) > ROSTER_NAME_HEIGHT):
        return f"identity mismatch ({pid}): manual override belongs to a namesake: {facts}; {club_ev}"
    if club_ok is not True and age_ok is False:
        age = card_identity(card)[0]
        tm_age = (cached_tm_club(pid) or {}).get("age")
        if None not in (age, tm_age) and abs(int(age) - int(tm_age)) > OVERRIDE_AGE_GAP:
            return f"identity mismatch ({pid}): manual override belongs to a namesake: {facts}; {club_ev}"
    return None


REJECT_MARKS = ("identity mismatch", "club mismatch", "age conflict", "position conflict", "several same-name")


async def find_tm_id(session, country, card, names=None, extra_names=(), skip_names=(), rejected=None):
    label = country_display_name(country)
    names = list(names or name_candidates(country, card))
    for n in extra_names:
        for v in [normalize_name(n), *sorted(player_name_alias_variants(country, n))]:
            if v and v not in names:
                names.append(v)
    override, how = resolve_override(country, card, names)
    namesake = await override_namesake(session, card, override) if override else None
    if override and not namesake:
        STATS["override_hits"] += 1
        return str(override), how, None, []
    if efhub.data_only(efhub.load_cache().get(str(card["id"]))):
        return None, None, "data-only card (no club, no GP price, level cap 1; not selectable in the game)", []
    rejected = dict(rejected or {})
    if namesake:
        rejected[str(override)] = namesake
    errors = []
    club = card_club(card) or ""
    tried = set(names) | {normalize_name(t) for t in quick_terms(names)}

    async def settle(pid, how, club_ok):
        if club_ok is not False or not _known(club):
            return pid, how, None, errors
        others = {**rejected, str(pid): how}
        more = await name_club_search(session, card, club, label, tried, others, errors, club_only=True)
        more = more or await squad_search(session, card, club, names, label, others, errors, exact=True)
        if more and more[0] != str(pid):
            if clubs.drop_vote(club, pid):
                LEARNED[:] = [n for n in LEARNED if not (n.startswith(f"alias {club} = ") and " pending (" in n)]
            return more[0], f"{more[1]}; the card's club breaks the tie over Transfermarkt {pid}", None, errors
        return pid, f"{how}; no same-name, same-age player found at {club}", None, errors

    if is_national_card(card) and not card.get("foreign"):
        hit = national_card_hit(names, await national_roster(session, country), card)
        if hit:
            return hit[0], hit[1], None, errors
    for pid, name in pesdb_candidates(session.conn, names, label):
        if pid in rejected:
            continue
        j = await verify(session, card, pid)
        ok, ev = _verdict(j, pid)
        if ok:
            return await settle(pid, f"pes.db '{name}' with Transfermarkt {label} numbers; {ev}", j["club"])
        rejected[pid] = ev
    roster = await national_roster(session, country)
    fp = card_fp(card, fetch=False)
    hit = roster_by_name(names, roster, fp, card["pos"])
    if hit and hit[0] not in rejected:
        ok, ev = await roster_name_check(session, country, card, hit[0], fp)
        if ok:
            return hit[0], f"{hit[1]}; {ev}", None, errors
        rejected[hit[0]] = ev
    known = None
    if fp and fp.get("weight") is not None:
        known = await asyncio.to_thread(known_cards, country, None, roster)
        pid, how = await asyncio.to_thread(twin_of, card, fp, known)
        if pid and pid not in rejected:
            return pid, how, None, errors
        if how:
            rejected["twin"] = how
    terms = quick_terms(names)
    full = [t for t in terms if len(t.split()) > 1] or terms[:1]
    for step, batch in enumerate((full, [t for t in terms if t not in full])):
        if step == 1 and roster:
            fp = fp or await asyncio.to_thread(card_fp, card)
        if step == 1 and fp and roster:
            if known is None:
                known = await asyncio.to_thread(known_cards, country, None, roster)
            pid, how = await asyncio.to_thread(roster_fingerprint, card, fp, roster, known, rejected)
            if pid:
                j = await fingerprint_check(session, card, pid)
                if j["ok"]:
                    return pid, f"{how}; {j['ev']}", None, errors
                rejected[pid] = f"{ROSTER_HOW} fingerprint -> Transfermarkt {pid} needs a club match: {j['ev']}"
            else:
                rejected["roster"] = f"{ROSTER_HOW}: {how}"
        failed = 0
        for term in batch:
            results = await quick_search(session, term)
            if results is None:
                errors.append(f"quick search '{term}' failed")
                failed += 1
                continue
            strict = len(term.split()) > 1
            fits = [r for r in results if r["pid"] not in rejected and _name_fits(names, r["name"], strict)]
            hit = await _pick_hit(card, club, fits, strict, rejected, names=names, label=label)
            if hit:
                return await settle(hit[0], f"quick search '{term}' -> {hit[1]}", hit[2])
        if step == 0 and batch and failed == len(batch):
            return None, None, "; ".join(rejected.values()) or None, errors
    page = await session.page()
    hint = position_search_phrase(card["pos"])
    for n in names:
        if n in skip_names:
            continue
        STATS["tm_id_searches"] += 1
        discovery.LOOKUP_ERRORS.clear()
        pid = await get_transfermarkt_id(n, page, country_label=label, position_hint=hint, espn=False,
                                         playwright=session.p)
        if not pid:
            errors += [f"web search '{n}': {e}" for e in discovery.LOOKUP_ERRORS]
        if not pid or str(pid) in rejected:
            continue
        await tm_club(session.p, str(pid))
        j = await verify(session, card, str(pid), strong=_profile_name_fits(names, str(pid)))
        ok, ev = _verdict(j, str(pid))
        if ok:
            return await settle(str(pid), f"get_transfermarkt_id('{n}', {label}, {hint}); {ev}", j["club"])
        rejected[str(pid)] = ev
    hit = await name_club_search(session, card, club, label, tried, rejected, errors)
    if hit:
        return await settle(hit[0], hit[1], hit[2])
    hit = await squad_search(session, card, club, names, label, rejected, errors)
    if hit:
        return await settle(hit[0], hit[1], hit[2])
    return None, None, "; ".join(rejected.values()) or None, errors


PICK_LIMIT = 3


def _nation_rank(r, label):
    if not label or not r.get("nations"):
        return 1
    return 0 if any(nation_labels_equivalent(n, label) for n in r["nations"]) else 2


def height_clash(card, pid):
    try:
        tm_height = (tm_profile_sync(pid) or {}).get("height")
    except ClubLookupFailed:
        return False
    height = card_identity(card)[1]
    return None not in (height, tm_height) and abs(height - tm_height) > identity.HEIGHT_TOLERANCE


async def _pick_hit(card, club, fits, strict, rejected, names=None, label=None, club_only=False):
    names = list(names or [normalize_name(card["name"])])
    pool = sorted(fits, key=lambda r: _nation_rank(r, label))
    clubby = [r for r in pool if _known(club) and clubs.same_club(club, r["club"])]
    others = [] if club_only else [r for r in pool if r not in clubby and _name_fits(names, r["name"], True)]
    passed, age_off = [], []
    for r in clubby + others[:PICK_LIMIT]:
        if not cached_tm_club(r["pid"]):
            _save_club(r["pid"], r["club"], {"name": r["name"]})
        strong = _strong_name(names, r["name"])
        if not strict and not strong and await asyncio.to_thread(_surname_clash, names, r["pid"], r["name"]):
            rejected[r["pid"]] = (f"identity mismatch: {r['name']}, {r['club'] or 'unknown'} ({r['pid']}): "
                                  f"shares only a given name with '{names[0]}', no surname in common")
            continue
        j = await asyncio.to_thread(judge, card, club, r["pid"], r["club"], strong, False)
        if j["ok"]:
            passed.append((r, j))
        elif j["age"] is False and strong and r in clubby and identity.is_full_name(r["name"]):
            age_off.append((r, {**j, "club": True, "ev": f"{clubs.evidence(club, r['club'])[1]}; same club and name "
                                                         f"outweigh the age ({j['ev']})"}))
            rejected[r["pid"]] = f"identity mismatch: {r['name']}, {r['club']} ({r['pid']}): {j['ev']}"
        elif j["ok"] is False or strict:
            rejected[r["pid"]] = f"identity mismatch: {r['name']}, {r['club'] or 'unknown'} ({r['pid']}): {j['ev']}"
    if not passed and len(age_off) == 1 and not await asyncio.to_thread(height_clash, card, age_off[0][0]["pid"]):
        passed = age_off
        rejected.pop(age_off[0][0]["pid"], None)
    with_club = [x for x in passed if x[1]["club"]]
    choice = with_club or ([] if club_only else passed)
    if len(choice) > 1:
        same_nation = [x for x in choice if _nation_rank(x[0], label) == 0]
        if len(same_nation) == 1:
            choice = same_nation
    if len(choice) != 1:
        if choice:
            shown = "; ".join(f"{r['name']} {r['club'] or 'unknown'} ({r['pid']})" for r, _j in choice)
            rejected["tie"] = f"several same-name candidates fit and nothing breaks the tie: {shown}"
        return None
    r, j = choice[0]
    ev = j["ev"] + await asyncio.to_thread(record_identity, card, club, r["pid"], r["club"], j)
    return r["pid"], f"{r['name']}; {ev}", j["club"]


ESPN_MAX_VARIANTS = 3
ESPN_DOWN = []


def espn_surname(name):
    words = normalize_name(name).split()
    return words[-1] if len(words) > 1 and len(words[-1]) >= 2 else None


async def espn_search(query, errors):
    if ESPN_DOWN:
        errors.append(f"ESPN search '{query}' skipped ({ESPN_DOWN[0]} earlier this run)")
        return None
    STATS["espn_searches"] += 1
    discovery.LOOKUP_ERRORS.clear()
    results = await asyncio.to_thread(discovery.espn_player_search, query)
    if results is None:
        why = ", ".join(discovery.LOOKUP_ERRORS) or "failed"
        ESPN_DOWN.append(why)
        _note(f"ESPN search switched off for this run: '{query}' {why}")
        errors.append(f"ESPN search '{query}' {why}")
    return results


def espn_club_matches(results, club):
    return [r for r in results or [] if any(clubs.same_club(club, t) for t in r["teams"])]


def _espn_shown(r):
    return f"{r['name']}, {' / '.join(t for t in r['teams'] if t) or 'no team'}"


async def name_club_search(session, card, club, label, tried, rejected, errors=None, club_only=False):
    errors = [] if errors is None else errors
    query = card["name"]
    results = await espn_search(query, errors)
    if results is None:
        return None
    pool, source = espn_club_matches(results, club), f"ESPN search '{query}'"
    surname = espn_surname(query)
    if not pool and surname:
        more = await espn_search(surname, errors)
        pool, source = espn_club_matches(more, club), f"ESPN search '{surname}'"
    if pool:
        source += " (ESPN team matches the card's club)"
    elif club_only:
        return None
    else:
        pool = discovery.espn_hint_filter(results, label, position_search_phrase(card["pos"]))
        source = f"ESPN search '{query}' (no ESPN team matches the card's club)"
    origin = {}
    for r in pool:
        for v in discovery.espn_name_variants([r], card["name"]):
            if v not in tried:
                origin.setdefault(v, r)
    variants = list(origin)[:ESPN_MAX_VARIANTS]
    for variant in variants:
        found = await quick_search(session, variant)
        if found is None:
            errors.append(f"quick search '{variant}' failed")
            continue
        fits = [r for r in found if r["pid"] not in rejected and _name_fits([variant], r["name"], True)]
        hit = await _pick_hit(card, club, fits, True, rejected, names=[normalize_name(card["name"])], label=label,
                              club_only=club_only)
        if hit:
            return (hit[0], f"{source} -> {_espn_shown(origin[variant])} -> quick search '{variant}' -> {hit[1]}",
                    hit[2])
    if not club_only:
        shown = ", ".join(f"'{v}'" for v in variants) or "no new name variants"
        rejected["espn"] = f"{source}: {shown}, none confirmed by name + age or club"
    return None


def _club_id(href):
    m = re.search(r"/verein/(\d+)", href or "")
    return m.group(1) if m else None


def parse_club_search(html):
    from bs4 import BeautifulSoup
    out = []
    for table in BeautifulSoup(html or "", "html.parser").select("table.items"):
        body = table.find("tbody")
        for tr in body.find_all("tr", recursive=False) if body else []:
            if tr.select_one("a[href*='/profil/spieler/']"):
                continue
            link = tr.select_one("td.hauptlink a[href*='/startseite/verein/']")
            cid = _club_id(link.get("href")) if link else None
            if not cid or any(r["id"] == cid for r in out):
                continue
            squad = tr.select_one("a[href*='/kader/verein/']")
            size = squad.get_text(strip=True) if squad else ""
            flag = tr.select_one("img.flaggenrahmen")
            out.append({"id": cid, "name": (link.get("title") or link.get_text(strip=True)).strip(),
                        "squad": int(size) if size.isdigit() else None,
                        "country": flag.get("title", "") if flag else ""})
    return out


def reserve_team(name):
    return any(t in clubs.RESERVE or re.fullmatch(r"[uy]\d{2}|sub|formacao", t) for t in clubs.fold(name).split())


def _home(r, label):
    return bool(label) and nation_labels_equivalent(r.get("country") or "", label)


def longer_club_name(card_club, results):
    words = set(clubs.fold(card_club).split())
    if len(words) < 2 or clubs.made_up(card_club):
        return None
    names = {r["name"]: set(clubs.fold(r["name"]).split()) for r in results if not reserve_team(r["name"])}
    hits = sorted((name for name in names if words < names[name]), key=lambda name: len(names[name]))
    return hits[0] if hits and all(names[hits[0]] <= names[name] for name in hits) else None


def pick_clubs(card_club, results, label=None):
    fits = [r for r in results if clubs.same_club(card_club, r["name"])]
    if not fits and (longer := longer_club_name(card_club, results)):
        fits = [r for r in results if clubs.same_club(longer, r["name"])]
    firsts = [r for r in fits if not reserve_team(r["name"])]
    exact = [r for r in firsts if clubs.fold(r["name"]) == clubs.fold(card_club)]
    if not firsts or clubs.made_up(card_club) and len(firsts) > 1 and not exact:
        return None
    home = [r for r in firsts if _home(r, label)]
    main = ([r for r in exact if r in home] or home or exact or firsts)[0]
    reserves = [r for r in fits
                if reserve_team(r["name"]) and r["squad"] != 0 and clubs.same_club(main["name"], r["name"])]
    reserves.sort(key=lambda r: r.get("country") != main.get("country"))
    return {"id": main["id"], "name": main["name"], "country": main.get("country") or "",
            "reserve": {"id": reserves[0]["id"], "name": reserves[0]["name"]} if reserves else None}


def club_search_terms(card_club):
    real = clubs.canonical(card_club)
    if not clubs.made_up(real):
        return [real]
    ties = list(dict.fromkeys(t["club"].split(";")[0].strip() for t in clubs.club_ties(card_club)))
    firsts = [t for t in ties if not reserve_team(t)] or ties
    if len(firsts) == 1:
        return [firsts[0]]
    return [] if ties else [clubs.place_part(card_club)]


CLUB_WORDS = {"al", "el", "sc", "fc", "cf", "ac", "afc", "sfc", "scc", "fk", "sk", "cd", "ca", "sd", "ud", "club",
              "sporting", "athletic", "deportivo", "united", "city", "saudi", "the"}


def club_core_term(club):
    words = [t for t in clubs.fold(club).split() if t not in CLUB_WORDS]
    long = [t for t in words if len(t) >= 4]
    if long:
        return max(long, key=len)
    return f"al-{words[0]}" if len(words) == 1 and clubs.fold(club).startswith(f"al {words[0]}") else None


async def find_club(session, card_club, errors, label=None):
    key = clubs.fold(card_club)
    scoped = f"{key}|{normalize_name(label)}" if label else key
    hit = cachedb.tm_club_search_get(scoped)
    if hit and _fresh(hit.get("t")):
        return hit
    terms = club_search_terms(card_club)
    real = terms[:1] if terms and not (clubs.made_up(card_club) and terms[0] == clubs.place_part(card_club)) else []
    core = club_core_term(real[0]) if real else None
    if core and clubs.fold(core) != clubs.fold(real[0]):
        terms.append(core)
    results, found = [], None
    for term in terms:
        STATS["tm_club_searches"] += 1
        html = await jf_tm.fetch_quick_search_html(session.p, term)
        if not html:
            errors.append(f"Transfermarkt club search '{term}' failed")
            continue
        if term == core:
            results += [r for r in parse_club_search(html) if r["id"] not in {x["id"] for x in results}]
            found = pick_clubs(real[0], results, label) or found
        else:
            results = parse_club_search(html)
            found = pick_clubs(card_club if term == clubs.place_part(card_club) else term, results, label)
        if found and _home(found, label) and (found.get("reserve") or term == core or not core):
            break
    if found:
        found["t"] = date.today().isoformat()
        cachedb.tm_club_search_put(scoped, found)
    return found


def parse_squad(html):
    from bs4 import BeautifulSoup
    table = BeautifulSoup(html or "", "html.parser").select_one("table.items")
    body = table.find("tbody") if table else None
    if body is None:
        return None
    out = []
    for tr in body.find_all("tr", recursive=False):
        link = tr.select_one("td.hauptlink a[href*='/profil/spieler/']")
        m = re.search(r"/spieler/(\d+)", link.get("href", "")) if link else None
        if not m:
            continue
        p = {"pid": m.group(1), "name": link.get_text(" ", strip=True)}
        for td in tr.find_all("td", recursive=False):
            text = td.get_text(" ", strip=True)
            born = re.match(r"^(.+?)\s*\((\d{1,2})\)$", text)
            if born and re.search(r"\d{4}", born.group(1)):
                p["born"], p["age"] = born.group(1), int(born.group(2))
            tall = re.fullmatch(r"(\d)[,.](\d{2})\s*m", text)
            if tall:
                p["height"] = int(tall.group(1)) * 100 + int(tall.group(2))
        pos = tr.select("table.inline-table tr")
        if len(pos) > 1:
            p["pos"] = pos[1].get_text(" ", strip=True)
        p["nations"] = [img.get("title", "") for img in tr.select("img.flaggenrahmen") if img.get("title")]
        out.append(p)
    return out


async def squad_players(session, team):
    hit = cachedb.tm_squad_get(team["id"])
    if hit and _fresh(hit.get("t")):
        return hit["players"]
    STATS["tm_squad_pages"] += 1
    html = await jf_tm.fetch_transfermarkt_paced(session.p, SQUAD_URL.format(cid=team["id"]),
                                                 f"Transfermarkt squad page {team['name']} [{team['id']}]")
    players = parse_squad(html)
    if players is None:
        return None
    cachedb.tm_squad_put(team["id"], {"name": team["name"], "players": players, "t": date.today().isoformat()})
    return players


def _name_words(name):
    return {t for t in clubs.fold(name).split() if len(t) >= 3 and t not in cardfetch.PARTICLES}


SOUND_COMMON = {"mhmd", "hmd", "bdl", "bdllh", "bdlh", "bd", "l", "ldn", "hsn", "hsyn"}
SQUAD_HEIGHT_TOLERANCE = 3


def _sound(word):
    s = re.sub(r"[aeiouy]", "", word.replace("gh", "g").replace("q", "k").replace("c", "k"))
    return re.sub(r"(.)\1+", r"\1", s)


def _sound_words(name):
    return {s for t in _name_words(name) if len(s := _sound(t)) >= 2 and s not in SOUND_COMMON}


def _born_year(born):
    m = re.search(r"\b(\d{4})\b", born or "")
    return int(m.group(1)) if m else None


def squad_fingerprint(card, fp, players):
    if not fp or fp.get("by") is None or not fp.get("height"):
        return []
    fits = [p for p in players if _born_year(p.get("born")) == fp["by"]
            and card["pos"] in (identity.tm_positions(p.get("pos")) or (set(), set()))[0]]
    if len(fits) != 1 or not fits[0].get("height"):
        return []
    if len(_name_words(fits[0]["name"])) > 1 and not shares_name(card["name"], fits[0]["name"]):
        return []
    return fits if abs(fits[0]["height"] - fp["height"]) <= SQUAD_HEIGHT_TOLERANCE else []


def _split_article(name):
    return " ".join(f"al {t[2:]}" if t.startswith("al") and len(t) >= 6 else t for t in clubs.fold(name).split())


def _telling_words(name):
    return {t for t in _name_words(name) if _sound(t) not in SOUND_COMMON}


def squad_matches(names, card_age, players, pos=None):
    names = [*names, *(split for n in names if (split := _split_article(n)) != clubs.fold(n))]
    words = set().union(*(_telling_words(n) for n in names)) if names else set()
    sounds = set().union(*(_sound_words(n) for n in names)) if names else set()
    strict = [p for p in players if _name_fits(names, p["name"], True)]
    aged = [p for p in strict if clubs.age_matches(card_age, p.get("age")) is not False]
    if aged or card_age is None:
        return aged
    same_role = [p for p in strict if pos in (identity.tm_positions(p.get("pos")) or (set(), set()))[0]]
    if same_role:
        return same_role
    shared = [(len(words & _name_words(p["name"])) + len(sounds & _sound_words(p["name"])), p) for p in players
              if clubs.age_matches(card_age, p.get("age")) is not False]
    best = max((score for score, _p in shared), default=0)
    return [p for score, p in shared if best and score == best]


def _squad_shown(p, team):
    born = f"born {p['born']}, " if p.get("born") else ""
    return f"{p['name']} ({born}age {_shown(p.get('age'))}, {team['name']})"


async def squad_search(session, card, club, names, label, rejected, errors, exact=False):
    if not _known(club):
        return None
    team = await find_club(session, club, errors, label)
    if not team:
        rejected["squad"] = f"Transfermarkt squad page: no Transfermarkt club found for {club}"
        return None
    card_age = (await asyncio.to_thread(card_identity, card))[0]
    fp = await asyncio.to_thread(card_fp, card)
    teams = [{"id": team["id"], "name": team["name"]}] + ([team["reserve"]] if team.get("reserve") else [])
    looked = []
    for t in teams[:SQUAD_PAGE_LIMIT]:
        players = await squad_players(session, t)
        if players is None:
            errors.append(f"Transfermarkt squad page {t['name']} [{t['id']}] failed")
            continue
        looked.append(f"{t['name']} [{t['id']}]")
        SQUAD_POSITIONS.update({p["pid"]: p["pos"] for p in players if p.get("pos")})
        players = [p for p in players if not keeper_clash(card["pos"], p.get("pos"))]
        if exact:
            hits = [p for p in players if _name_fits(names, p["name"], True)
                    and clubs.age_matches(card_age, p.get("age"))]
        else:
            hits = squad_matches(names, card_age, players, card["pos"])
        built = not hits and not exact
        if built:
            hits = squad_fingerprint(card, fp, players)
        if not hits:
            continue
        fits = [{"pid": p["pid"], "name": p["name"], "club": t["name"], "nations": p.get("nations") or []}
                for p in hits if p["pid"] not in rejected]
        judged = club if clubs.same_club(club, t["name"]) else t["name"]
        earlier = rejected.pop("tie", None)
        hit = await _pick_hit(card, judged, fits, True, rejected, names=names, label=label, club_only=True)
        if hit:
            p = next(x for x in hits if x["pid"] == hit[0])
            by = (f" by birth year {fp['by']}, position {card['pos']} and height {fp['height']} cm (the name "
                  f"differs)") if built else ""
            how = f"Transfermarkt squad page {t['name']} [{t['id']}] -> {_squad_shown(p, t)}{by}; {hit[1]}"
            return hit[0], how, hit[2]
        if "tie" in rejected:
            return None
        if earlier:
            rejected["tie"] = earlier
    if looked:
        rejected["squad"] = (f"Transfermarkt squad page {', '.join(looked)}: no player matching the name and age "
                             f"{_shown(card_age)} (within 1 year), nor a single player of the card's birth year, "
                             f"position and height")
    return None


ROSTER_FACTS = {}
SQUAD_POSITIONS = {}
_ROSTERS = {}
_TMAPI_LAST = [0.0]


def _fresh_days(day, ttl):
    age = _age_days(day)
    return age is not None and age < ttl


def national_career(pid):
    pid = str(pid)
    hit = cachedb.get("tm_career", pid)
    if hit and _fresh_days(hit.get("t"), CLUB_TTL_DAYS):
        return hit["clubs"]
    wait = _TMAPI_LAST[0] + TMAPI_MIN_INTERVAL - time.time()
    if wait > 0:
        time.sleep(wait)
    STATS["tm_api"] += 1
    _progress(f"national career API [{pid}]")
    data = jf_tm.fetch_national_career_history(pid)
    _TMAPI_LAST[0] = time.time()
    if data is None:
        return None
    rows = [{"club_id": str(h.get("clubId")), "games": h.get("gamesPlayed"), "number": h.get("shirtNumber"),
             "state": h.get("careerState")} for h in data.get("history") or [] if h.get("clubId")]
    cachedb.put("tm_career", pid, {"clubs": rows, "t": date.today().isoformat()})
    return rows


def _read_db():
    import sqlite3
    return sqlite3.connect(f"file:{cachedb.DB_PATH}?mode=ro", uri=True)


def nation_team(country, conn=None):
    key = normalize_name(country)
    hit = cachedb.get("tm_nation", key)
    if hit and _fresh_days(hit.get("t"), NATION_TTL_DAYS if hit.get("id") else 30):
        return hit.get("id")
    label = country_display_name(key)
    db = _read_db()
    try:
        pids = [str(r[0]) for r in db.execute(
            "SELECT player_id FROM jersey WHERE country = ? GROUP BY player_id ORDER BY COUNT(*) DESC", (label,))
            if str(r[0]).isdigit()]
    finally:
        db.close()
    found, asked = None, set()
    for pid in pids[:5]:
        career = national_career(pid) or []
        ids = [c["club_id"] for c in career if c["club_id"] not in asked]
        if not ids:
            continue
        asked.update(ids)
        STATS["tm_api"] += 1
        teams = jf_tm.fetch_clubs_by_ids(ids)
        for cid, club in teams.items():
            if nation_labels_equivalent(club.get("name"), label) and jf_tm.is_senior_national_club(club):
                found = {"id": str(cid), "name": club.get("name")}
                break
        if found:
            break
    cachedb.put("tm_nation", key, {**(found or {"id": None}), "t": date.today().isoformat()})
    return found["id"] if found else None


async def national_roster(session, country):
    key = normalize_name(country)
    if key in _ROSTERS:
        return _ROSTERS[key]
    team = await asyncio.to_thread(nation_team, key)
    label = country_display_name(key)
    pages = []
    if team:
        this_year = date.today().year
        for season in identity.season_ids():
            rkey = f"{team}|{season}"
            hit = cachedb.get("tm_roster", rkey)
            ttl = ROSTER_TTL_DAYS if season >= this_year - 1 else 365
            if hit and _fresh_days(hit.get("t"), ttl):
                pages.append((season, [{**p, "seen": hit.get("t")} for p in hit["players"]]))
                continue
            STATS["tm_roster_pages"] += 1
            _progress(f"national squad page {label} {season}")
            html = await jf_tm.fetch_transfermarkt_paced(session.p, identity.ROSTER_URL.format(club=team, season=season),
                                                         f"Transfermarkt national squad {label} {season}")
            if not html:
                continue
            players = identity.parse_roster(html) or []
            cachedb.put("tm_roster", rkey, {"players": players, "t": date.today().isoformat()})
            pages.append((season, [{**p, "seen": date.today().isoformat()} for p in players]))
    roster = identity.merge_rosters(pages)
    for p in roster:
        ROSTER_FACTS[p["pid"]] = p
    _ROSTERS[key] = roster
    return roster


def card_fp(card, fetch=True):
    cid = str(int(card["id"]))
    if fetch:
        try:
            fp = efhub.cached_fingerprint(cid, ovr=card.get("ovr"), pos=card.get("pos"))
        except efhub.Blocked:
            raise
        except efhub.EfhubError:
            return None
        entry = efhub.load_cache().get(cid) or {}
    else:
        entry = efhub.load_cache().get(cid)
        if not entry or "weight" not in entry or entry.get("age") is None or "rating" not in entry:
            return None
        fp = {k: entry.get(k) for k in efhub.FINGERPRINT}
        fp.update(rating=float(entry["rating"]), prof=list(entry.get("prof") or []),
                  semi=list(entry.get("semi") or []), club=entry.get("club"))
    if fp.get("age") is None:
        return None
    fp["year"] = int((entry.get("t") or date.today().isoformat())[:4])
    fp["by"] = fp["year"] - fp["age"]
    return fp


def _card_cache_entries():
    return _load_json(CARD_CACHE_PATH).get("cards") or {}


def known_cards(country, conn=None, roster=()):
    key = normalize_name(country)
    names = {}
    db = _read_db()
    try:
        for pid, name in db.execute("SELECT DISTINCT p.player_id, p.name FROM players p "
                                    "JOIN game_data g ON g.player_id = p.player_id WHERE g.country = ?", (key,)):
            names.setdefault(normalize_name(name), set()).add(str(pid))
    finally:
        db.close()
    out = {}
    for k, e in _card_cache_entries().items():
        parts = k.split("|")
        if len(parts) < 4 or parts[0] != key or parts[3] != "Standard" or not e.get("id"):
            continue
        pids = names.get(normalize_name(parts[1])) or set()
        if len(pids) == 1:
            out[str(e["id"])] = {"pid": next(iter(pids)), "name": parts[1], "pos": parts[2], "ovr": e.get("ovr"),
                                 "via": "players-file row"}
    for cid, e in load_cache().items():
        if e.get("nation") == key and e.get("tm_id") and e.get("status") in (NUMBERS, NO_NUMBERS) and cid not in out \
                and not _needs_reverify(e):
            out[cid] = {"pid": str(e["tm_id"]), "name": e.get("name"), "pos": e.get("pos"), "ovr": None,
                        "via": "identified earlier"}
    listed = {}
    for hit in cachedb.pesdb_lists(f"standard|{cardfetch.norm(country)}|").values():
        for c in hit.get("cards") or []:
            if c.get("type", "Standard") == "Standard":
                listed.setdefault(str(c["id"]), c)
    for cid, c in listed.items():
        if cid in out:
            continue
        hits = [p for p in roster if identity.names_fit([c["name"]], p["name"])
                and not keeper_clash(c["pos"], p.get("pos"))]
        if len(hits) == 1:
            p = hits[0]
            out[cid] = {"pid": p["pid"], "name": p["name"], "pos": c["pos"], "ovr": c["ovr"], "via": "squad page name",
                        "born": p.get("born"), "height": p.get("height")}
    return out


def _known_fp(cid, k, fp):
    kfp = card_fp({"id": cid, "ovr": k.get("ovr"), "pos": k.get("pos")}, fetch=False)
    if kfp is not None:
        return kfp
    e = efhub.load_cache().get(str(cid))
    if e and e.get("age") is not None and e.get("t"):
        if int(e["t"][:4]) - e["age"] != fp["by"] or e.get("height") != fp.get("height"):
            return None
    elif k.get("born"):
        by = identity.birth_year(k["born"])
        if by != fp["by"] or (k.get("height") and fp.get("height")
                              and abs(k["height"] - fp["height"]) > identity.HEIGHT_TOLERANCE):
            return None
    else:
        return None
    return card_fp({"id": cid, "ovr": k.get("ovr"), "pos": k.get("pos")}, fetch=True)


def twin_of(card, fp, known):
    owners = {}
    for cid, k in known.items():
        if cid == str(card["id"]) or not str(k["pid"]).isdigit():
            continue
        kfp = _known_fp(cid, k, fp)
        if kfp is None or not identity.same_player(fp, kfp) or unrelated_names(card["id"], card["name"], cid, k["name"]):
            continue
        if not identity.positions_compatible(fp, card["pos"], kfp, k.get("pos") or card["pos"]):
            continue
        owners.setdefault(str(k["pid"]), (cid, k))
    if len(owners) > 1:
        shown = ", ".join(f"{k['name']} #{cid}" for cid, k in owners.values())
        return None, f"efHUB fingerprint shared by several known players ({shown})"
    if not owners:
        return None, None
    pid, (cid, k) = next(iter(owners.items()))
    return pid, (f"{TWIN_HOW} #{cid} '{k['name']}' ({k['via']}): same efHUB player, "
                 f"{identity.fp_text(fp)}")


def roster_fingerprint(card, fp, roster, known, rejected):
    pick, _cands, why = identity.by_fingerprint(roster, fp, card["pos"], fp["year"], exclude=set(rejected))
    if not pick:
        return None, why
    if not shares_name(card["name"], pick["name"]):
        return None, f"{identity.describe(pick)} fits the squad pages, but shares no part of the name"
    for cid, k in known.items():
        if str(k["pid"]) != pick["pid"] or cid == str(card["id"]):
            continue
        kfp = card_fp({"id": cid, "ovr": k.get("ovr"), "pos": k.get("pos")}, fetch=True)
        if kfp and not identity.same_player(fp, kfp, strict=False):
            return None, (f"{identity.describe(pick)} fits the squad pages, but their card #{cid} '{k['name']}' "
                          f"is another player ({identity.fp_text(kfp)})")
    return pick["pid"], (f"{ROSTER_HOW} fingerprint -> {identity.describe(pick)}: only player born "
                         f"{fp['by']} with {fp.get('foot')} foot, {fp.get('height')} cm, {card['pos']}; card name "
                         f"'{card['name']}' not found by Transfermarkt's quick search")


def is_national_card(card):
    entry = efhub.load_cache().get(str(int(card["id"]))) or {}
    return "club" in entry and not _known(entry["club"])


def national_card_hit(names, roster, card):
    fp = card_fp(card, fetch=False)
    if not fp:
        return None
    p, why = identity.national_card_player(roster, names, fp, card["pos"])
    if not p:
        return None
    return p["pid"], f"{ROSTER_HOW} name -> {identity.describe(p)}; club not listed on efHUB, a national-team card: {why}"


def roster_by_name(names, roster, fp, pos=None):
    age, year = (fp.get("age"), fp.get("year")) if fp else (None, None)
    hits = [p for p in identity.by_name(roster, names, age, year) if not keeper_clash(pos, p.get("pos"))]
    if len(hits) > 1 and age is not None:
        hits = [p for p in hits if identity.birth_year(p.get("born")) == year - age]
    if len(hits) != 1:
        return None
    p = hits[0]
    return p["pid"], f"{ROSTER_HOW} name -> {identity.describe(p)}"



async def roster_name_check(session, country, card, pid, fp=None):
    roster = await national_roster(session, country)
    p = next((x for x in roster or [] if x["pid"] == str(pid)), None)
    fp = fp or card_fp(card, fetch=False)
    conflict = identity.roster_conflict(p, fp, card["pos"]) if p else None
    if conflict:
        return False, f"identity mismatch ({pid}): {conflict}"
    j = await fingerprint_check(session, card, str(pid))
    verdict = _verdict(j, pid)
    single_name_elsewhere = p and len(p["name"].split()) == 1 and j["club"] is False
    if verdict[0] is not True and j["age"] and p and fp and not single_name_elsewhere:
        height, tm_height = fp.get("height"), p.get("height")
        fits = identity.position_fits(p.get("pos"), fp, card["pos"])
        if (height is not None and tm_height is not None and abs(height - tm_height) <= ROSTER_NAME_HEIGHT
                and fits is not False):
            return True, (f"club not confirmed ({j['ev']}); name, age, height ({height} cm, squad page "
                          f"{tm_height} cm) and position agree with the squad page")
    return verdict


def _search_name(how):
    m = re.match(r"get_transfermarkt_id\('([^']*)'", how or "")
    return m.group(1) if m else None


FINGERPRINT_HOW = "fingerprint ->"


def _fingerprint_unchecked(hit):
    how = hit.get("how") or ""
    return FINGERPRINT_HOW in how and "; club " not in how


def _roster_name_unchecked(hit):
    how = hit.get("how") or ""
    return how.startswith(f"{ROSTER_HOW} name") and "; club " not in how


def _needs_reverify(hit):
    if hit.get("tm_id") and (_fingerprint_unchecked(hit) or _roster_name_unchecked(hit)):
        return True
    return not (hit.get("club_ok") or not hit.get("tm_id") or hit.get("how", "").startswith("manual override"))


async def fingerprint_check(session, card, pid):
    hit = cached_tm_club(pid)
    tm = hit["club"] if hit else roster_club(pid) or await tm_club(session.p, pid)
    return await asyncio.to_thread(judge, card, card_club(card) or "", pid, tm, False)


async def _reverify(session, country, card, hit):
    if not _needs_reverify(hit):
        return hit, None
    if _roster_name_unchecked(hit):
        ok, ev = await roster_name_check(session, country, card, hit["tm_id"])
    elif FINGERPRINT_HOW in (hit.get("how") or ""):
        await national_roster(session, country)
        ok, ev = _verdict(await fingerprint_check(session, card, hit["tm_id"]), hit["tm_id"])
    else:
        ok, ev = await verify_club(session, card, hit["tm_id"])
    if ok:
        base = re.split(r"; (?:club |identity by |age )", hit["how"])[0]
        hit = {**hit, "club_ok": True, "how": f"{base}; {ev}"}
        _put(str(card["id"]), hit)
        return hit, None
    skip = [n for n in [_search_name(hit.get("how"))] if n]
    return None, {"skip_names": skip, "rejected": {str(hit["tm_id"]): ev}}


async def tm_id_for_card(session, country, card, extra_names=()):
    try:
        return await _tm_id_for_card(session, country, card, extra_names)
    except ClubLookupFailed as exc:
        return None, str(exc)


async def _tm_id_for_card(session, country, card, extra_names=()):
    country = normalize_name(country)
    cid = str(card["id"])
    if (country, cid) in RUN_MISSES:
        STATS["run_memo_hits"] += 1
        return None, RUN_MISSES[(country, cid)]["note"]
    page = no_page_entry(country, card)
    if page:
        return None, page["note"]
    hit = _unless_overridden(country, card, load_entry(cid))
    retry = {}
    if hit and hit.get("nation") == country and _entry_valid(hit):
        if hit.get("tm_id"):
            hit, retry = await _reverify(session, country, card, hit)
            if hit:
                STATS["cache_hits"] += 1
                return hit["tm_id"], f"standard_tm ({hit['how']})"
        elif hit.get("status") in (UNRESOLVED, NOT_FOUND_STATUS):
            moved = migrate_nation_reject(hit, country_display_name(country))
            if moved:
                _put(cid, moved)
                STATS["cache_hits"] += 1
                return moved["tm_id"], f"standard_tm ({moved['how']})"
            STATS["cache_hits"] += 1
            return None, f"standard_tm: {hit.get('note')}"
    names = name_candidates(country, card)
    pid, how, rejected, errors = await find_tm_id(session, country, card, names, extra_names, **(retry or {}))
    if not pid:
        entry = _not_found(country, card, names + list(extra_names), rejected, errors)
        return None, entry["note"]
    return pid, how


_SHARED = {}


def _runner():
    runner = _SHARED.get("runner")
    if runner is None:
        runner = _SHARED["runner"] = asyncio.Runner()
        atexit.register(_shutdown)
    return runner


async def _shared_session():
    session = _SHARED.get("session")
    if session is None:
        from playwright.async_api import async_playwright
        playwright = await async_playwright().start()
        session = _SHARED["session"] = Session(playwright, init_db())
        _SHARED["playwright"] = playwright
    return session


def _shutdown():
    runner, session = _SHARED.pop("runner", None), _SHARED.pop("session", None)
    if runner is None:
        return
    if session is not None:
        async def close():
            await session.close()
            await _SHARED.pop("playwright").stop()
        try:
            runner.run(close())
        except Exception:
            pass
        session.conn.close()
    runner.close()


_HOUSEKEPT = []


def _housekeeping():
    if not _HOUSEKEPT:
        prune_stale_cache()
        backfill_club_ties()
        _HOUSEKEPT.append(True)


def _with_session(work):
    async def go():
        return await work(await _shared_session())
    return _runner().run(go())


def tm_id_for_card_sync(country, card):
    return _with_session(lambda session: tm_id_for_card(session, country, card))


def numbers_for_pid_sync(country, card, pid):
    label = country_display_name(normalize_name(country))
    return _with_session(lambda session: _numbers_for_id(session, card, str(pid), label, country=country))


def _not_found(country, card, names, rejected, errors):
    entry = {"nation": country, "name": card["name"], "pos": card["pos"], "status": None, "tm_id": None,
             "how": "get_transfermarkt_id", "t": date.today().isoformat()}
    if rejected and not errors and any(m in rejected for m in REJECT_MARKS):
        entry.update(status=UNRESOLVED, note=rejected, club_rejected=True)
        _put(str(card["id"]), entry)
        return entry
    detail = "; ".join([x for x in [rejected, *errors] if x]) or f"no source found {names}"
    if errors:
        entry["note"] = f"{NOT_FOUND} ({detail})"
    else:
        entry.update(status=NOT_FOUND_STATUS, note=f"{NOT_FOUND}, searched again after {NOT_FOUND_RETRY_DAYS} days "
                                                   f"({detail})")
        _put(str(card["id"]), entry)
    RUN_MISSES[(country, str(card["id"]))] = entry
    return entry


def _settled_from_cache(conn, hit, label, cid):
    pid = hit.get("tm_id")
    db_nums = tm_numbers(conn, pid, label) if pid else []
    if hit["status"] == NUMBERS and db_nums:
        STATS["cache_hits"] += 1
        return _result(hit, db_nums, cached=True)
    if hit["status"] == NO_NUMBERS and db_nums:
        hit = {**hit, "status": NUMBERS, "numbers": db_nums, "note": "Transfermarkt numbers found in pes.db"}
        _put(cid, hit)
        STATS["cache_hits"] += 1
        return _result(hit, db_nums, cached=True)
    if hit["status"] != NUMBERS:
        STATS["cache_hits"] += 1
        return _result(hit, [], cached=True)
    return None


def cached_result(country, card):
    country = normalize_name(country)
    label = country_display_name(country)
    cid = str(card["id"])
    page = no_page_entry(country, card)
    if page:
        return _result(page, [], cached=True)
    hit = _unless_overridden(country, card, load_entry(cid))
    if not hit or hit.get("nation") != country or not _entry_valid(hit):
        return None
    if migrate_nation_reject(hit, label) or _needs_reverify(hit):
        return None
    conn = init_db()
    try:
        return _settled_from_cache(conn, hit, label, cid)
    finally:
        conn.close()


async def check_card(session, country, card, refresh=False):
    try:
        return await _check_card(session, country, card, refresh)
    except ClubLookupFailed as exc:
        base = {"nation": normalize_name(country), "name": card["name"], "pos": card["pos"], "status": None}
        return _result({**base, "note": str(exc)}, [], cached=False, transient=True)


async def _check_card(session, country, card, refresh=False):
    country = normalize_name(country)
    label = country_display_name(country)
    cid = str(card["id"])
    page = no_page_entry(country, card)
    if page:
        if (load_entry(cid) or {}).get("note") != page["note"]:
            _put(cid, page)
        return _result(page, [], cached=True)
    if (country, cid) in RUN_MISSES and not refresh:
        STATS["run_memo_hits"] += 1
        entry = RUN_MISSES[(country, cid)]
        return _result(entry, [], cached=True, transient=entry.get("status") is None)
    hit = _unless_overridden(country, card, load_entry(cid))
    retry = {}
    if hit and hit.get("nation") == country and not refresh and _entry_valid(hit):
        moved = migrate_nation_reject(hit, label)
        if moved:
            _put(cid, moved)
            hit = moved
        hit, retry = await _reverify(session, country, card, hit)
    if hit and hit.get("nation") == country and not refresh and _entry_valid(hit):
        settled = _settled_from_cache(session.conn, hit, label, cid)
        if settled:
            return settled
        pid = hit.get("tm_id")
        status, nums, note = await _numbers_for_id(
            session, card, pid, label, trust_id=hit.get("how", "").startswith("manual override"), country=country)
        if status is None:
            return _result({**hit, "note": note}, [], cached=False, transient=True)
        entry = {**hit, "status": status, "numbers": nums, "note": f"{note} (Transfermarkt rows were missing)",
                 "t": date.today().isoformat()}
        _put(cid, entry)
        return _result(entry, nums, cached=False)

    names = name_candidates(country, card)
    base = {"nation": country, "name": card["name"], "pos": card["pos"]}
    pid, how, rejected, errors = await find_tm_id(session, country, card, names, **(retry or {}))
    if not pid:
        entry = _not_found(country, card, names, rejected, errors)
        return _result(entry, [], cached=False, transient=entry["status"] is None)
    if not how.startswith("manual override"):
        base["club_ok"] = True

    status, nums, note = await _numbers_for_id(
        session, card, str(pid), label, trust_id=how.startswith("manual override"), country=country)
    if status is None:
        return _result({**base, "status": None, "tm_id": str(pid), "how": how, "note": note}, [],
                       cached=False, transient=True)
    entry = {**base, "status": status, "tm_id": str(pid), "how": how, "numbers": nums,
             "note": note, "t": date.today().isoformat()}
    _put(cid, entry)
    return _result(entry, nums, cached=False)


def _put(cid, entry):
    cachedb.standard_tm_put(cid, {k: v for k, v in entry.items() if v not in (None, [])})


def _result(entry, nums, cached, transient=False):
    club = re.search(r"\bclub .*", entry.get("how") or "")
    return {
        "club": club.group(0) if club else None,
        "status": entry.get("status"),
        "usable": entry.get("status") == NUMBERS and bool(nums),
        "tm_id": entry.get("tm_id"),
        "numbers": list(nums),
        "how": entry.get("how"),
        "note": entry.get("note"),
        "cached": cached,
        "transient": transient,
    }


async def check_cards(country, cards, refresh=False, session=None):
    _housekeeping()
    session = session or await _shared_session()
    results = {}
    try:
        for card in cards:
            results[str(card["id"])] = await check_card(session, country, card, refresh=refresh)
    except Blocked as e:
        e.results = results
        raise
    return results


def national_roster_sync(country):
    return _with_session(lambda session: national_roster(session, country))


def check_cards_sync(country, cards, refresh=False):
    return _runner().run(check_cards(country, cards, refresh=refresh))


def main(argv):
    if len(argv) >= 2 and argv[1] == "--clear":
        print(f"cleared {clear_nation(argv[0])} cached entries for {argv[0]}")
        return 0
    if len(argv) < 3:
        print("usage: standard_numbers.py COUNTRY POS CARD_ID... | standard_numbers.py COUNTRY --clear")
        return 2
    country, pos, ids = argv[0], argv[1], argv[2:]
    cards, _info = cardfetch.standard_cards(country, pos)
    by_id = {c["id"]: c for c in cards}
    missing = [i for i in ids if i not in by_id]
    if missing:
        print(f"not in the pesdb Standard {country} {pos} list: {missing}")
        return 2
    t0 = time.time()
    try:
        results = check_cards_sync(country, [by_id[i] for i in ids])
    except Blocked as e:
        print(f"STOPPED: {e}")
        results = getattr(e, "results", {})
    for cid, r in results.items():
        c = by_id[cid]
        print(f"{cid:>9} {c['name']:<24} {r['status']:<11} tm={r['tm_id']} nums={r['numbers']} "
              f"{'cached' if r['cached'] else 'fetched'} | {r['how']} | {r['note']}")
    print(f"stats {STATS} in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    from common import runlock
    runlock.hold()
    sys.exit(main(sys.argv[1:]))
