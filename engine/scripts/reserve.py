import asyncio
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import cachedb
import cardfetch
import efhub
import prune_moved_highlights as moved
import reserve_store
import siteclubs
import standard_numbers
import tmfetch
from common import playerfile, runlock
from common.nations import RESERVE, RESERVE_PATH
from common.paths import CARD_CACHE_PATH
from efootball_build import card_key
from jersey_fetch import transfermarkt
from jersey_fetch.espn import espn_request_json
from jersey_fetch.lineup import espn_name, match_recent, name_variants
from jersey_fetch.names import normalize_name
from jersey_fetch.players_file import build_player_profiles, country_display_name
from standard import matching
from standard.data import set_player_name

STORE = reserve_store.STORE
OVERRIDES_PATH = ROOT / "data" / "overrides.json"
RETRY_DAYS = 14
ATHLETE_URL = "https://site.web.api.espn.com/apis/common/v3/sports/soccer/athletes/{}"


def load():
    return playerfile.read(RESERVE_PATH) if RESERVE_PATH.is_file() else []


def card_label(row):
    return f"{row['name']} ({row['position']} {row['rating']:.2f})"


def _key(row):
    return reserve_store.entry_key(row["name"], row["position"], row["card_type"], row["rating"])


def _fresh(day, days):
    return bool(day) and day > (date.today() - timedelta(days=days)).isoformat()


def known(row):
    entry = cachedb.get(STORE, _key(row)) or {}
    return entry if entry.get("pid") else {}


def pinned(row, card):
    pins = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8")).get(RESERVE) or {}
    pins = {normalize_name(name): str(pid) for name, pid in pins.items()}
    return next((pins[name] for name in map(normalize_name, (row["name"], card.get("name") or "")) if name in pins), None)


def search_terms(names):
    swapped = [" ".join(reversed(name.split())) for name in names if len(name.split()) == 2]
    terms = standard_numbers.quick_terms(names)
    full = [term for term in terms if term in names]
    return list(dict.fromkeys([*full, *swapped, *terms]))


async def _find_player(session, row, card):
    names = list(dict.fromkeys(normalize_name(name) for name in (card["name"], row["name"])))
    override = pinned(row, card)
    if override:
        return override, None
    club = standard_numbers.card_club(card) or ""
    rejected, errors = {}, []
    for term in search_terms(names):
        results = await standard_numbers.quick_search(session, term)
        if results is None:
            errors.append(f"Transfermarkt search '{term}' failed")
            continue
        strict = len(term.split()) > 1
        fits = [r for r in results if r["pid"] not in rejected and standard_numbers._name_fits(names, r["name"], strict)]
        hit = await standard_numbers._pick_hit(card, club, fits, strict, rejected, names=names)
        if hit:
            return str(hit[0]), None
    hit = await standard_numbers.squad_search(session, card, club, names, None, rejected, errors)
    if hit:
        return str(hit[0]), None
    return None, "; ".join([*rejected.values(), *errors]) or f"no Transfermarkt player found for {names}"


async def identify(session, row):
    entry = cachedb.get(STORE, _key(row)) or {}
    override = pinned(row, entry.get("card") or {})
    if override:
        if entry.get("pid") == override:
            return entry
    elif entry.get("pid") or _fresh(entry.get("missed"), RETRY_DAYS):
        return entry
    card = entry.get("card")
    if not card:
        found, _requests = await asyncio.to_thread(
            cardfetch.resolve, row["name"], row["position"], row["card_type"], row["rating"],
            cardfetch.LIST_MIN_INTERVAL)
        if not found:
            entry = {"missed": date.today().isoformat(), "why": "card not found on pesdb"}
            cachedb.put(STORE, _key(row), entry)
            return entry
        card = {key: found.get(key) for key in reserve_store.CARD_FIELDS}
        cachedb.put(STORE, _key(row), {"card": card})
    pid, why = await _find_player(session, row, card)
    player = (await asyncio.to_thread(tmfetch.api_by_id, "players", [pid])).get(pid) if pid else None
    if not player:
        entry = {"card": card, "missed": date.today().isoformat(), "why": why or f"Transfermarkt has no player {pid}"}
    else:
        entry = {"card": card, "pid": pid, "name": player["name"],
                 "full_name": (player.get("nationalityDetails") or {}).get("passportName") or None,
                 "born": ((player.get("lifeDates") or {}).get("dateOfBirth") or "")[:10] or None}
    cachedb.put(STORE, _key(row), entry)
    return entry


def candidates(rows, match):
    if not rows:
        return []
    profiles = build_player_profiles(rows)
    alts = {}
    for row in rows:
        entry = known(row)
        names = [entry.get("name"), entry.get("full_name"), (entry.get("card") or {}).get("name")]
        alts.setdefault(normalize_name(row["name"]), set()).update(
            normalize_name(variant) for name in names if name for variant in name_variants(name))
    pairs = []
    for player in match["roster"]:
        flags = match_recent(profiles, {**match, "roster": [player]}, alts)["flags"]
        pairs += [(player, key) for key, hit in flags.items() if hit]
    return pairs


def parse_born(text):
    found = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text or "")
    return f"{found[3]}-{int(found[2]):02d}-{int(found[1]):02d}" if found else None


def espn_born(athlete_id):
    if not athlete_id:
        return None
    entry = cachedb.get(STORE, f"espn|{athlete_id}")
    if entry and (entry["born"] or _fresh(entry["t"], RETRY_DAYS)):
        return entry["born"]
    try:
        athlete = espn_request_json(ATHLETE_URL.format(athlete_id)).get("athlete") or {}
    except requests.RequestException:
        return None
    born = parse_born(athlete.get("displayDOB"))
    cachedb.put(STORE, f"espn|{athlete_id}", {"born": born, "t": date.today().isoformat()})
    return born


def in_national_team(pid, country, event_id):
    key = f"career|{pid}|{normalize_name(country)}"
    entry = cachedb.get(STORE, key)
    if entry and entry["event"] == event_id:
        return entry["listed"]
    team = standard_numbers.nation_team(country)
    data = transfermarkt.fetch_national_career_history(pid) if team else None
    if data is None:
        return False
    listed = str(team) in {str(item.get("clubId")) for item in data.get("history") or []}
    cachedb.put(STORE, key, {"event": event_id, "listed": listed})
    return listed


def same_person(player, entry, country, event_id):
    born = espn_born(player.get("athlete_id"))
    if born and born == entry.get("born"):
        return True, f"born {born} on ESPN and Transfermarkt"
    if in_national_team(entry["pid"], country, event_id):
        return True, f"in the {country_display_name(country)} team on Transfermarkt"
    return False, (f"ESPN's player was born {born or '(not listed)'}, the card's player {entry.get('born') or '(not listed)'}, "
                   f"and Transfermarkt does not list them for {country_display_name(country)}")


def row_name(country, entry, position, nation_names):
    pid = entry["pid"]
    if nation_names:
        return nation_names[0], None
    owner = matching.name_owner(country, entry["name"], position)
    if owner is None or str(owner) == pid:
        return entry["name"], None
    name, notes = matching.pick_new_name(country, pid, entry["card"], position, [entry["name"]])
    return name, None if name else f"name '{entry['name']}' belongs to another player ({'; '.join(notes)})"


def confirmed_cards():
    cards = json.loads(CARD_CACHE_PATH.read_text(encoding="utf-8")).get("cards") or {}
    return {(key, str(card["id"])) for key, card in cards.items()
            if key.startswith(f"{RESERVE}|") and card.get("status") == "confirmed"}


def highlight_card(row, entry, country):
    return {"line": row["line"], "country": country, "name": entry["name"], "pos": row["position"],
            "rating": row["rating"], "pid": entry["pid"], "card": str(entry["card"]["id"]),
            "ovr": entry["card"].get("ovr"), "asof": None, "query": entry["card"]["name"]}


def moved_away(row, entry, country, sources, nations):
    if row["card_type"] != "Highlight":
        return None
    _row, verdict, why = moved.check([highlight_card(row, entry, country)], sources, nations)[0]
    return why if verdict == "remove" else None


def check_highlights(today):
    rows = [row for row in load() if row["card_type"] == "Highlight"]
    card_nations = siteclubs.load()["nations"]
    cards, unknown = [], []
    for row in rows:
        entry = known(row)
        if entry:
            cards.append(highlight_card(row, entry, card_nations.get(str(entry["card"]["id"]), "")))
        else:
            unknown.append(row)
    results = moved.check(cards, moved.Sources(today), moved.nation_names()) if cards else []
    by_line = {row["line"]: row for row in rows}
    return [(by_line[card["line"]], verdict, why) for card, verdict, why in results], unknown


async def call_up(session, country, nation_rows, row_ids, rows, pairs, event_id, out=print):
    result = {"items": [], "replaced": set(), "dropped": [], "players": []}
    sources = moved.Sources(date.today().isoformat())
    nations = moved.nation_names()
    confirmed = confirmed_cards()
    settled = set()
    for player, key in pairs:
        cards = [row for row in rows if normalize_name(row["name"]) == key]
        shown = f"ESPN {espn_name(player)}"
        try:
            entries = [(row, await identify(session, row)) for row in cards]
        except (standard_numbers.Blocked, tmfetch.Blocked, cardfetch.Unavailable, efhub.EfhubError) as exc:
            out(f"  {'reserve':<10} ! {shown} may be {cards[0]['name']}, not checked: {exc}")
            continue
        for row, entry in entries:
            if not entry.get("pid"):
                out(f"  {'reserve':<10} ? {shown} may be {card_label(row)}, left in the reserve: {entry.get('why')}")
                continue
            same, why = await asyncio.to_thread(same_person, player, entry, country, event_id)
            if not same:
                out(f"  {'reserve':<10} {shown} is not {card_label(row)}: {why}")
                continue
            if _key(row) in settled:
                continue
            settled.add(_key(row))
            gone = await asyncio.to_thread(moved_away, row, entry, country, sources, nations)
            if gone:
                out(f"  {'reserve':<10} - {card_label(row)} removed: {gone}")
                result["dropped"].append((row, gone))
                continue
            mine = [other for other in nation_rows
                    if row_ids.get((normalize_name(other["name"]), other["position"])) == entry["pid"]]
            taken = next((other for other in mine if other["position"] == row["position"]), None)
            name, problem = row_name(country, entry, row["position"], [other["name"] for other in mine])
            if problem:
                out(f"  {'reserve':<10} ! {card_label(row)} left in the reserve: {problem}")
                continue
            if taken:
                result["replaced"].add(taken["line"])
            card = entry["card"]
            result["items"].append({
                "row": row, "name": name, "tm_name": name, "card_name": card["name"], "pos": row["position"],
                "rating": row["rating"], "recent": True, "prof": playerfile.position_list(row["proficient_positions"]),
                "semi": playerfile.position_list(row["semiproficient_positions"]), "card_id": str(card["id"]),
                "type": row["card_type"], "ovr": card["ovr"], "max": card.get("max") or card["ovr"],
                "tm_id": entry["pid"], "jersey": player.get("jersey"),
                "status": "confirmed" if (card_key(RESERVE, row["name"], row["position"], row["card_type"], row["rating"]),
                                          str(card["id"])) in confirmed else "likely"})
            if player not in result["players"]:
                result["players"].append(player)
            out(f"  {'reserve':<10} + {card_label(row)} called up: {shown}, {why}"
                + (f"; replaces the Standard card {card_label(taken)}" if taken else ""))
    return result


def take_out(rows):
    gone = {_key(row) for row in rows}
    with runlock.section("reserve list"):
        playerfile.write(RESERVE_PATH, [row for row in load() if _key(row) not in gone], playerfile.RESERVE_COLUMNS)


def remember_names(items):
    for item in items:
        set_player_name(item["tm_id"], item["name"])


async def identify_all(names):
    from playwright.async_api import async_playwright
    from jersey_fetch.storage import init_db

    wanted = {normalize_name(name) for name in names}
    rows = [row for row in load() if not wanted or normalize_name(row["name"]) in wanted]
    missing = []
    conn = init_db()
    async with async_playwright() as playwright:
        session = standard_numbers.Session(playwright, conn)
        try:
            for number, row in enumerate(rows, start=1):
                entry = await identify(session, row)
                if entry.get("pid"):
                    print(f"  {number}/{len(rows)} {card_label(row)} = {entry['name']}, born {entry['born']} "
                          f"[{entry['pid']}], card {entry['card']['id']}", flush=True)
                else:
                    missing.append(row)
                    print(f"  {number}/{len(rows)} ? {card_label(row)}: {entry.get('why')}", flush=True)
        finally:
            conn.close()
    print(f"{len(rows)} reserve cards, {len(missing)} not linked to a player")


if __name__ == "__main__":
    asyncio.run(identify_all(sys.argv[1:]))
