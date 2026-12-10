import json
import os
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import cachedb

from common.paths import DB_PATH
from jersey_fetch import espn
from jersey_fetch.constants import EXCLUDE_FROM_ESPN_RECENT
from jersey_fetch.espn import espn_seed_entry, fetch_latest_espn_roster, map_recent_players_with_unmatched
from jersey_fetch.matching import (
    _espn_token_equiv,
    compatible_name_tokens,
    espn_full_given_family_aliases,
    espn_roster_role_compatible,
)
from jersey_fetch.names import nation_labels_equivalent, normalize_name
from jersey_fetch.players_file import country_display_name, local_position_role, parse_recent_flag

RESULT_DELAY = timedelta(hours=float(os.environ.get("EFOOTBALL_ESPN_RESULT_DELAY_HOURS", "3")))
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"


def _stamp():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _when(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None


def _schedule(key):
    return cachedb.get("espn_schedule", key)


def newer_match(ev, entry):
    have = entry.get("date") or ""
    have = have if have[:1].isdigit() else ""
    return bool(ev) and ev.get("id") != entry.get("event_id") and ev.get("date", "")[:10] > have


def _stale(entry, sched):
    if not sched:
        return False
    now = datetime.now(timezone.utc)
    fetched = _when(entry.get("t")) or datetime.min.replace(tzinfo=timezone.utc)
    last = sched.get("last")
    if newer_match(last, entry) and fetched < (_when(sched.get("t")) or now):
        return True
    for ev in sched.get("next") or []:
        kickoff = _when(ev.get("date"))
        if kickoff and kickoff + RESULT_DELAY <= now and newer_match(ev, entry) and fetched < kickoff + RESULT_DELAY:
            return True
    return False


def needs_refetch(key):
    entry = cachedb.get("espn_lineup", key)
    return not entry or bool(entry.get("pinned")) or _stale(entry, _schedule(key))


def _schedule_note(sched):
    if not sched:
        return "no schedule entry, run scripts/fetch_next_matches.py"
    upcoming = [ev for ev in sched.get("next") or [] if _when(ev.get("date")) and
                _when(ev["date"]) + RESULT_DELAY > datetime.now(timezone.utc)]
    return f"next match {upcoming[0]['date'][:10]}" if upcoming else "no next match on ESPN yet"


def _as_match(entry):
    return {**entry, "roster": [{**p, "aliases": set(p["aliases"])} for p in entry["roster"]]}


def _as_entry(match, pinned):
    roster = [{**p, "aliases": sorted(p["aliases"])} for p in match["roster"]]
    return {**match, "roster": roster, "pinned": pinned, "t": _stamp()}


def _show(entry, note):
    title = entry.get("match_name") or f"Match {entry['event_id']}"
    print(f"  {'lineup':<10} {title} · {entry['date']} · {entry['lineup_url']}{note}", flush=True)


def latest_lineup(country, refresh=False, game_id=None, game_index=1, quiet=False, reuse_pinned=False):
    key = normalize_name(country)
    label = country_display_name(country)
    pinned = bool(game_id) or game_index != 1
    entry = cachedb.get("espn_lineup", key)
    sched = _schedule(key)
    reusable = reuse_pinned or not (entry or {}).get("pinned")
    if entry and not refresh and not pinned and reusable and not _stale(entry, sched):
        note = f"cached {entry['t'][:10]}, {_schedule_note(sched)}"
        if "roster" not in entry:
            if not quiet:
                print(f"  {'lineup':<10} no ESPN match for {label} ({note}); recent flags left as they are",
                      flush=True)
            return None
        if not quiet:
            _show(entry, f" ({note})")
        return _as_match(entry)
    roles = {p["athlete_id"]: p["role"] for p in (entry or {}).get("roster", [])
             if p.get("athlete_id") and p.get("role")}
    before, started = espn.REQUESTS[0], time.monotonic()
    failed = None
    try:
        match = fetch_latest_espn_roster(label, game_id, game_index=game_index,
                                         team_id=(entry or {}).get("team_id"), known_roles=roles)
    except requests.RequestException as exc:
        match, failed = None, exc
    cost = f"{espn.REQUESTS[0] - before} ESPN requests, {time.monotonic() - started:.1f}s"
    if match:
        cachedb.put("espn_lineup", key, _as_entry(match, pinned))
        _show(match, f" ({cost})")
        return match
    if failed and (entry or {}).get("roster"):
        _show(entry, f" (cached {entry['t'][:10]}; ESPN failed: {failed}; {cost})")
        return _as_match(entry)
    if failed:
        print(f"  {'lineup':<10} ! ESPN failed ({failed}); recent flags left as they are ({cost})", flush=True)
        return None
    cachedb.put("espn_lineup", key, {"t": _stamp()})
    print(f"  {'lineup':<10} no ESPN match for {label}; recent flags left as they are ({cost})", flush=True)
    return None


def name_variants(name):
    toks = (name or "").split()
    if not toks:
        return []
    out = [" ".join(toks)]
    if len(toks) > 2:
        out += [f"{toks[0]} {t}" for t in toks[1:]]
    return out


def row_profile(name, positions):
    return {"name": name, "roles": {r for r in (local_position_role(p) for p in positions) if r}}


def file_pids(country):
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT g.player_id, p.name FROM game_data g JOIN players p ON p.player_id = g.player_id "
            "WHERE g.country = ?", (normalize_name(country),)).fetchall()
    finally:
        conn.close()
    out = {}
    for pid, name in rows:
        out.setdefault(normalize_name(name), set()).add(str(pid))
    return out


def _official_names(pids):
    if not pids:
        return {}
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        marks = ", ".join("?" * len(pids))
        return {str(p): n for p, n in conn.execute(
            f"SELECT player_id, name FROM players WHERE player_id IN ({marks})", sorted(pids))}
    finally:
        conn.close()


def _card_names(country):
    try:
        with open(CARD_NAMES_PATH, encoding="utf-8") as fh:
            table = json.load(fh).get(country) or {}
    except (OSError, ValueError):
        table = {}
    out = {}
    for file_name, pesdb_name in table.items():
        out.setdefault(normalize_name(file_name), set()).add(pesdb_name)
    return out


def alt_names(country, keys, keyed_pids, extra=None):
    nation = normalize_name(country)
    pids = {p for key in keys for p in keyed_pids.get(key, ())}
    official = _official_names(pids)
    cards = {}
    for entry in cachedb.standard_tm_all().values():
        if entry.get("nation") == nation and entry.get("tm_id") and entry.get("name"):
            cards.setdefault(str(entry["tm_id"]), set()).add(entry["name"])
    aliases = _card_names(nation)
    out = {}
    for key in keys:
        names = set(aliases.get(key, ())) | set((extra or {}).get(key, ()))
        for pid in keyed_pids.get(key, ()):
            tm = cachedb.tm_club_get(pid) or {}
            names |= {official.get(pid), tm.get("name"), tm.get("full_name"), *cards.get(pid, ())}
        variants = {normalize_name(v) for n in names if n for v in name_variants(n)}
        out[key] = {v for v in variants if v != key and len(v.split()) > 1}
    return out


def evidence(country, keyed_pids, extra_numbers=None):
    nation = normalize_name(country)
    label = country_display_name(nation)
    team = str((cachedb.get("tm_nation", nation) or {}).get("id") or "")
    year = datetime.now(timezone.utc).year
    pages = {}
    for season in (year, year - 1):
        page = cachedb.get("tm_roster", f"{team}|{season}") if team else None
        for p in (page or {}).get("players", []):
            pages.setdefault(str(p.get("pid")), []).append((season, p.get("number")))
    pids = sorted({pid for group in keyed_pids.values() for pid in group})
    numbers = {}
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        for pid in pids:
            for country_name, number in conn.execute(
                    "SELECT country, number FROM jersey WHERE player_id = ?", (pid,)):
                if number is not None and nation_labels_equivalent(country_name, label):
                    numbers.setdefault(pid, set()).add(int(number))
    finally:
        conn.close()

    def check(key, player):
        known, called = set((extra_numbers or {}).get(key, ())), []
        for pid in keyed_pids.get(key, ()):
            known |= numbers.get(pid, set())
            for season, number in pages.get(pid, []):
                called.append(f"Transfermarkt {label} squad {season}/{str(season + 1)[2:]}")
                if number is not None:
                    known.add(int(number))
            for club in (cachedb.get("tm_career", pid) or {}).get("clubs", []):
                if team and str(club.get("club_id")) == team:
                    if club.get("number") is not None:
                        known.add(int(club["number"]))
                    if club.get("state") == "CURRENT_NATIONAL_PLAYER":
                        called.append("current national player on Transfermarkt")
        jersey = player.get("jersey")
        if jersey is not None and int(jersey) in known:
            return True, f"ESPN #{jersey} is one of his Transfermarkt numbers", True
        shown = "/".join(str(n) for n in sorted(known)) or "none"
        detail = f"ESPN #{jersey if jersey is not None else '?'}, his Transfermarkt numbers {shown}"
        if jersey is not None and known:
            return False, f"{detail}: the numbers disagree", False
        if called:
            return True, f"{called[0]}; {detail}", False
        return False, f"{detail}, no recent call-up", False
    return check


def espn_name(player):
    fulls = espn_full_given_family_aliases(player["aliases"]) or sorted(player["aliases"])
    return max(fulls, key=lambda a: (len(a.split()), len(a), a)).title()


def _in_order(short, long):
    i = 0
    for tok in long:
        if i < len(short) and tok == short[i]:
            i += 1
    return i == len(short)


def _contained(a, b):
    x, y = a.replace("-", " ").split(), b.replace("-", " ").split()
    if len(x) < 2 or len(y) < 2 or x[0] != y[0] or x == y:
        return False
    short, long = (x, y) if len(x) <= len(y) else (y, x)
    return _in_order(short, long)


def _loose(name):
    return " ".join(name.replace("-", " ").replace("'", " ").replace("\u2019", " ").split())


def _same_name(key, player):
    mine = _loose(key)
    return next((a for a in sorted(player["aliases"]) if len(mine.split()) > 1 and _loose(a) == mine), None)


def _alias_hit(key, player, alts):
    fulls = espn_full_given_family_aliases(player["aliases"])
    via = sorted(n for n in alts.get(key, ()) if any(compatible_name_tokens(n, a) for a in fulls))
    if via:
        return via[0]
    return next((a for a in sorted(fulls) if _contained(key, a)), None)


def _mononym_hit(key, player):
    if len(key.split()) != 1 or len(key) < 4:
        return None
    tokens = sorted({t for a in player["aliases"] for t in a.split() if not t.endswith(".")})
    return next((t for t in tokens if _espn_token_equiv(key, t)), None)


def _given_name_hint(key, player):
    mine = _loose(key).split()
    if len(mine) < 2 or len(mine[0]) < 3:
        return None
    for alias in espn_full_given_family_aliases(player["aliases"]):
        theirs = _loose(alias).split()
        if theirs[0] == mine[0] and theirs[-1][0] == mine[-1][0]:
            return alias
    return None


def match_recent(profiles, match, alts=None, confirm=None):
    flags, numbers, unmatched = map_recent_players_with_unmatched(profiles, match)
    result = {"flags": flags, "numbers": numbers, "unmatched": unmatched, "by_alias": [], "ambiguous": [],
              "unconfirmed": [], "hints": [], "roster": len(match["roster"]) if match else 0}
    if not match or not unmatched:
        return result
    alts = alts or {}
    confirm = confirm or (lambda _key, _player: (True, "not checked", True))
    open_rows = [k for k in profiles if not flags.get(k) and k not in EXCLUDE_FROM_ESPN_RECENT]
    hits = []
    for i, player in enumerate(unmatched):
        for key in open_rows:
            same = _same_name(key, player)
            if same:
                hits.append((i, key, same, "same"))
                continue
            if not espn_roster_role_compatible(profiles[key]["roles"], player.get("role")):
                continue
            via = _alias_hit(key, player, alts)
            if via:
                hits.append((i, key, via, "alias"))
                continue
            token = _mononym_hit(key, player)
            if token:
                hits.append((i, key, token, "mononym"))
    per_player = Counter(i for i, _k, _v, _m in hits)
    per_row = Counter(k for _i, k, _v, _m in hits)
    taken, decided, claimed = set(), set(), set()
    for i, key, via, kind in hits:
        if per_player[i] != 1 or per_row[key] != 1:
            continue
        decided.add(i)
        if kind == "same":
            ok, why, strong = True, "the same name apart from hyphens or apostrophes", True
        else:
            ok, why, strong = confirm(key, unmatched[i])
        if kind == "mononym" and not strong:
            continue
        if not ok:
            result["unconfirmed"].append((espn_name(unmatched[i]), profiles[key]["name"], via, why))
            continue
        flags[key] = True
        if unmatched[i].get("jersey") is not None:
            numbers[key] = espn_seed_entry(match, unmatched[i]["jersey"])
        taken.add(i)
        claimed.add(key)
        result["by_alias"].append((espn_name(unmatched[i]), profiles[key]["name"], via, why))
    for i in sorted(per_player):
        if i not in decided:
            rows = sorted({profiles[k]["name"] for j, k, _v, _m in hits if j == i})
            result["ambiguous"].append((espn_name(unmatched[i]), rows))
    for i, player in enumerate(unmatched):
        if i in taken or i in per_player:
            continue
        for key in open_rows:
            if key in claimed or key in per_row:
                continue
            if not espn_roster_role_compatible(profiles[key]["roles"], player.get("role")):
                continue
            if not _given_name_hint(key, player):
                continue
            ok, why, strong = confirm(key, player)
            if strong:
                result["hints"].append((espn_name(player), profiles[key]["name"], why))
    result["unmatched"] = [p for i, p in enumerate(unmatched) if i not in taken]
    return result


def file_flags(raw_lines):
    out = {}
    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = [p.strip() for p in stripped.split(",")]
        flag = next((f for f in (parse_recent_flag(p) for p in parts[2:]) if f is not None), None)
        if parts[0] and flag is not None:
            out.setdefault(normalize_name(parts[0]), set()).add(flag)
    return out


def report(profiles, before, result):
    flags = result["flags"]
    roster = result["roster"]
    matched = sum(1 for v in flags.values() if v)
    alias_note = ""
    if result["by_alias"]:
        alias_note = f" ({len(result['by_alias'])} under another name of the same player)"
    if not roster:
        print(f"  {'recent':<10} the latest ESPN match lists no players for this nation; every row is set False")
    else:
        print(f"  {'recent':<10} {matched} of {roster} squad players matched to rows{alias_note}")
    for shown, row, via, why in result["by_alias"]:
        print(f"  {'recent':<10}   ESPN {shown} = {row} (as '{via}'; {why})")
    for shown, row, via, why in result["unconfirmed"]:
        print(f"  {'recent':<10} ! ESPN {shown} may be {row} (as '{via}') but is unconfirmed ({why}); left False")
    up = sorted(profiles[k]["name"] for k, v in flags.items() if v and before.get(k) != {True})
    down = sorted(profiles[k]["name"] for k, v in flags.items() if not v and True in before.get(k, ()))
    if up:
        print(f"  {'recent':<10} now True: {', '.join(up)}")
    if down:
        print(f"  {'recent':<10} now False: {', '.join(down)}")
    for shown, rows in result["ambiguous"]:
        print(f"  {'recent':<10} ! ESPN {shown} fits several rows under other names ({', '.join(rows)}); left False")
    for shown, row, why in result["hints"]:
        print(f"  {'recent':<10} ? ESPN {shown} could be {row}: same first name and position group, {why}; "
              f"left False (add a PLAYER_NAME_ALIASES entry if it is the same player)")
    if result["unmatched"]:
        names = ", ".join(espn_name(p) for p in result["unmatched"])
        print(f"  {'recent':<10} squad players with no row: {names}")
