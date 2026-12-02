import asyncio
import json
import os
import re
import shutil
import sys
import time
from datetime import date
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import cardfetch
import fetch_game_data
from jersey_fetch import run as jf_run
from jersey_fetch import transfermarkt as jf_tm
from jersey_fetch.constants import DEBUG_HTML_DIR
from jersey_fetch.discovery import get_transfermarkt_id
from jersey_fetch.names import (
    nation_labels_equivalent,
    normalize_name,
    player_name_alias_variants,
)
from jersey_fetch.players_file import country_display_name, position_search_phrase
from jersey_fetch.storage import (
    get_manual_override,
    init_db,
    load_jersey_entries_for_player,
    merge_jersey_entries,
    store_jersey_entries,
    strip_seeded_head_entries,
)

CACHE_PATH = ROOT / "data" / "standard_tm_cache.json"
CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"
TM_PAUSE = 5

NUMBERS, NO_NUMBERS, NO_ID, UNRESOLVED = "numbers", "no_numbers", "no_id", "unresolved"

STATS = {"tm_id_searches": 0, "tm_scrapes": 0, "cache_hits": 0, "override_hits": 0, "tm_rows_reused": 0,
         "invalidated": 0}
TRUSTED_HOW = ("manual override", "get_transfermarkt_id")


class Blocked(Exception):
    pass


def load_cache():
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(cache):
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(CACHE_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, CACHE_PATH)


def _entry_valid(entry):
    return entry.get("how", "").startswith(TRUSTED_HOW) and entry.get("note") != "from pes.db"


def prune_stale_cache():
    cache = load_cache()
    kept = {cid: e for cid, e in cache.items() if _entry_valid(e)}
    removed = sorted(set(cache) - set(kept))
    if removed:
        save_cache(kept)
        STATS["invalidated"] += len(removed)
    return removed


def clear_nation(country):
    key = normalize_name(country)
    cache = load_cache()
    kept = {cid: e for cid, e in cache.items() if e.get("nation") != key}
    removed = len(cache) - len(kept)
    if removed:
        save_cache(kept)
    return removed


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
        o = fetch_game_data.get_manual_override(country, n, position=pos)
        if o:
            return str(o), f"manual override (fetch_game_data) for '{n}'"
    return None, None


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
    await asyncio.sleep(TM_PAUSE)
    if seeds and seen.get("html") and not seen.get("error"):
        stored = load_jersey_entries_for_player(session.conn, pid)
        merged = stored
        for seed in reversed(seeds):
            merged = merge_jersey_entries(seed, merged)
        if merged != stored:
            row = session.conn.execute("SELECT name FROM players WHERE player_id = ?", (str(pid),)).fetchone()
            store_jersey_entries(session.conn, pid, row[0] if row else name, merged)
    return seen.get("html"), bool(seen.get("error"))


async def _numbers_for_id(session, card, pid, label, trust_id=False):
    conn = session.conn
    nums = tm_numbers(conn, pid, label)
    if nums:
        STATS["tm_rows_reused"] += 1
        return NUMBERS, nums, "reused Transfermarkt rows in pes.db"
    snap = _snapshot(conn, pid)
    html, timed_out = await _scrape_numbers(session, card["name"], pid, label)
    if timed_out:
        _restore(conn, pid, snap)
        return None, [], "Transfermarkt timeout; not cached"
    if html and jf_tm.html_looks_like_waf_challenge(html):
        _restore(conn, pid, snap)
        raise Blocked(f"bot check on Transfermarkt page for {card['name']} [{pid}]")
    countries = sorted({e["country"] for e in _split_seeds(conn, pid, label)[1] if e.get("country")})
    matches = any(nation_labels_equivalent(label, c) for c in countries)
    if countries and not matches and not trust_id:
        _restore(conn, pid, snap)
        return UNRESOLVED, [], f"id {pid} has national numbers only for {', '.join(countries)}"
    nums = tm_numbers(conn, pid, label)
    if nums:
        return NUMBERS, nums, "scraped from Transfermarkt"
    citizenship = _citizenship(html)
    if citizenship and not trust_id and not any(nation_labels_equivalent(c, label) for c in citizenship):
        _restore(conn, pid, snap)
        return UNRESOLVED, [], f"id {pid} citizenship {', '.join(citizenship)}, not {label}"
    verified = "citizenship " + ", ".join(citizenship) if citizenship else "nation unverified"
    return NO_NUMBERS, [], f"no senior national numbers ({verified})"


async def find_tm_id(session, country, card, names=None, extra_names=()):
    label = country_display_name(country)
    names = list(names or name_candidates(country, card))
    for n in extra_names:
        for v in [normalize_name(n), *sorted(player_name_alias_variants(country, n))]:
            if v and v not in names:
                names.append(v)
    pid, how = resolve_override(country, card, names)
    if pid:
        STATS["override_hits"] += 1
        return str(pid), how
    page = await session.page()
    hint = position_search_phrase(card["pos"])
    for n in names:
        STATS["tm_id_searches"] += 1
        pid = await get_transfermarkt_id(n, page, country_label=label, position_hint=hint)
        await asyncio.sleep(TM_PAUSE)
        if pid:
            return str(pid), f"get_transfermarkt_id('{n}', {label}, {hint})"
    return None, None


async def tm_id_for_card(session, country, card, extra_names=()):
    country = normalize_name(country)
    cid = str(card["id"])
    hit = load_cache().get(cid)
    if hit and hit.get("nation") == country and _entry_valid(hit):
        if hit.get("tm_id"):
            STATS["cache_hits"] += 1
            return hit["tm_id"], f"standard_tm_cache ({hit['how']})"
        if hit.get("status") == NO_ID:
            STATS["cache_hits"] += 1
            return None, f"standard_tm_cache: {hit.get('note')}"
    names = name_candidates(country, card)
    pid, how = await find_tm_id(session, country, card, names, extra_names)
    if not pid:
        _put(cid, {"nation": country, "name": card["name"], "pos": card["pos"], "status": NO_ID,
                   "tm_id": None, "how": "get_transfermarkt_id",
                   "note": f"no Transfermarkt id for {names + list(extra_names)}",
                   "t": date.today().isoformat()})
        return None, "no Transfermarkt id from override or search"
    return pid, how


async def check_card(session, country, card, refresh=False):
    country = normalize_name(country)
    label = country_display_name(country)
    cid = str(card["id"])
    cache = load_cache()
    hit = cache.get(cid)
    if hit and hit.get("nation") == country and not refresh and _entry_valid(hit):
        pid = hit.get("tm_id")
        db_nums = tm_numbers(session.conn, pid, label) if pid else []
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
        status, nums, note = await _numbers_for_id(
            session, card, pid, label, trust_id=hit.get("how", "").startswith("manual override"))
        if status is None:
            return _result({**hit, "note": note}, [], cached=False, transient=True)
        entry = {**hit, "status": status, "numbers": nums, "note": f"{note} (Transfermarkt rows were missing)",
                 "t": date.today().isoformat()}
        _put(cid, entry)
        return _result(entry, nums, cached=False)

    names = name_candidates(country, card)
    base = {"nation": country, "name": card["name"], "pos": card["pos"]}
    pid, how = await find_tm_id(session, country, card, names)
    if not pid:
        entry = {**base, "status": NO_ID, "tm_id": None, "how": "get_transfermarkt_id",
                 "note": f"no Transfermarkt id for {names}", "t": date.today().isoformat()}
        _put(cid, entry)
        return _result(entry, [], cached=False)

    status, nums, note = await _numbers_for_id(
        session, card, str(pid), label, trust_id=how.startswith("manual override"))
    if status is None:
        return _result({**base, "status": None, "tm_id": str(pid), "how": how, "note": note}, [],
                       cached=False, transient=True)
    entry = {**base, "status": status, "tm_id": str(pid), "how": how, "numbers": nums,
             "note": note, "t": date.today().isoformat()}
    _put(cid, entry)
    return _result(entry, nums, cached=False)


def _put(cid, entry):
    cache = load_cache()
    cache[cid] = {k: v for k, v in entry.items() if v not in (None, [])}
    save_cache(cache)


def _result(entry, nums, cached, transient=False):
    return {
        "status": entry.get("status"),
        "usable": entry.get("status") == NUMBERS and bool(nums),
        "tm_id": entry.get("tm_id"),
        "numbers": list(nums),
        "how": entry.get("how"),
        "note": entry.get("note"),
        "cached": cached,
        "transient": transient,
    }


async def check_cards(country, cards, refresh=False):
    from playwright.async_api import async_playwright

    debug_existed = os.path.isdir(DEBUG_HTML_DIR)
    prune_stale_cache()
    conn = init_db()
    results = {}
    try:
        async with async_playwright() as p:
            session = Session(p, conn)
            try:
                for card in cards:
                    results[str(card["id"])] = await check_card(session, country, card, refresh=refresh)
            except Blocked as e:
                e.results = results
                raise
            finally:
                await session.close()
    finally:
        conn.close()
        if not debug_existed and os.path.isdir(DEBUG_HTML_DIR):
            shutil.rmtree(DEBUG_HTML_DIR, ignore_errors=True)
    return results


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
        results = asyncio.run(check_cards(country, [by_id[i] for i in ids]))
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
    sys.exit(main(sys.argv[1:]))
