import argparse
import heapq
import json
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import cachedb
import cardfetch
import clubs
from common import runlock
import efhub
import fetch_game_data
import identity
import sort_players
import squad_sim
import standard_numbers
from efootball_build import card_key, norm as _norm
from fetch_game_data import load_player_id_map, parse_line, replace_country_game_data, resolve_players_file, resolve_row_id
from gameplan.constants import DB_PATH
from jersey_fetch import lineup
from jersey_fetch.names import normalize_name
from jersey_fetch.players_file import country_display_name, local_position_role

CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"
ACTIONS = ("remove", "relink", "rating", "link", "unresolved", "ok")


class Stopped(Exception):
    pass


def load_standard_rows(country):
    rows = []
    with open(resolve_players_file(country), encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            ok, data = parse_line(text, n)
            if not ok:
                raise ValueError(data["error"])
            if data["card_type"] == "Standard":
                rows.append({**data, "line": n})
    return rows


def file_names(country, fallback=()):
    names = []
    try:
        with open(resolve_players_file(country), encoding="utf-8") as fh:
            for n, line in enumerate(fh, start=1):
                text = line.strip()
                if text and not text.startswith("#"):
                    ok, data = parse_line(text, n)
                    if ok:
                        names.append(data["name"])
    except OSError:
        names = [r["name"] for r in fallback]
    counts = {}
    for name in names:
        counts[_norm(name)] = counts.get(_norm(name), 0) + 1
    return counts


def load_card_cache():
    try:
        with open(CARD_CACHE_PATH, encoding="utf-8") as fh:
            return json.load(fh).get("cards", {})
    except (OSError, ValueError):
        return {}


def load_aliases(country):
    try:
        with open(CARD_NAMES_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {_norm(k): v for k, v in (data.get(country) or {}).items()}


STRONG_TIERS = (
    ("exact name", lambda want, got: cardfetch.name_score(want, got) == 3),
    ("name tokens", lambda want, got: cardfetch.name_score(want, got) == 2),
    ("loose name", lambda want, got: cardfetch.loose_score(want, got) == 3),
    ("phonetic name", lambda want, got: cardfetch.name_score(want, got) == 1),
)


def _people(cards, pos):
    people = {}
    for c in cards:
        if c["pos"] == pos and c["type"] == "Standard":
            people.setdefault(cardfetch.base_id(c["id"]), []).append(c)
    return people


def _closest(cards, rating):
    level = int(float(rating))
    return min(cards, key=lambda c: (abs(c["ovr"] - level), cards.index(c)))


def _core_tokens(name):
    return [t for t in cardfetch.norm(name).split() if t not in cardfetch.PARTICLES]


def first_name_only(name, card_name):
    tokens = _core_tokens(name)
    if len(tokens) < 2:
        return False
    rest = " ".join(tokens[1:])
    if cardfetch.loose_score(rest, card_name) or cardfetch.name_score(rest, card_name):
        return False
    return not any(cardfetch._token_match(t, u) for t in tokens[1:] for u in _core_tokens(card_name))


def match_card(cards, name, pos, rating):
    people = _people(cards, pos)
    for how, test in STRONG_TIERS:
        hits = [cs for cs in people.values()
                if any(test(name, c["name"]) and not first_name_only(name, c["name"]) for c in cs)]
        if len(hits) == 1:
            return {"card": _closest(hits[0], rating), "how": how}
        if hits:
            names = ", ".join(sorted(f"{cs[0]['name']} #{cs[0]['id']}" for cs in hits))
            return {"ambiguous": f"{how} matches {names}", "cards": [_closest(cs, rating) for cs in hits]}
    level = int(float(rating))
    weak = [c for cs in people.values() for c in cs
            if cardfetch.loose_score(name, c["name"]) >= 1 and abs(c["ovr"] - level) <= 1
            and not first_name_only(name, c["name"])]
    if weak:
        return {"weak": ", ".join(f"{c['name']} #{c['id']} OVR {c['ovr']}" for c in weak), "cards": weak}
    return {}


def card_club(card):
    return standard_numbers.card_club(card)


_ID_MAP = {}


def row_player(country, row):
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        if "map" not in _ID_MAP:
            _ID_MAP["map"] = load_player_id_map(conn)
        name_map, ambiguous = _ID_MAP["map"]
        data = {"name": row["name"], "position": row["position"]}
        try:
            return str(resolve_row_id(conn, country, data, name_map, ambiguous, row["line"]))
        except ValueError:
            return None
    finally:
        conn.close()


_ROSTER_LOADED = set()


def tm_club(country, pid):
    if not standard_numbers.cached_tm_club(pid) and country not in _ROSTER_LOADED:
        _ROSTER_LOADED.add(country)
        try:
            standard_numbers.national_roster_sync(country)
        except standard_numbers.Blocked:
            raise
        except Exception as exc:
            print(f"  {'tm':<10} national squad pages unavailable ({exc}); profile pages instead", flush=True)
    return standard_numbers.tm_club_sync(pid)


def row_club(country, row):
    pid = row_player(country, row)
    if not pid:
        return None, None
    try:
        return pid, tm_club(country, pid)
    except standard_numbers.ClubLookupFailed:
        return pid, None


def known_club(card):
    club = card_club(card)
    return None if not club or clubs.is_unknown(club) else club


def club_check(country, row, card):
    club = known_club(card)
    if not club:
        return None, f"card #{card['id']} club unknown on efHUB"
    pid, tm = row_club(country, row)
    if not pid:
        return None, f"club {club}; row has no Transfermarkt id in pes.db"
    ok, ev = standard_numbers.identity_compare(card, club, pid, tm)
    return ok, f"{ev} (TM {pid})"


def approx_check(country, row, card):
    pid, tm = row_club(country, row)
    if not pid:
        return None, None, "row has no Transfermarkt id in pes.db; identity not checked"
    j = standard_numbers.judge(card, known_club(card) or "", pid, tm)
    return j["ok"], j["age"], f"{j['ev']} (TM {pid})"


def identity_gate(country, row, card):
    ok, age_ok, ev = approx_check(country, row, card)
    if age_ok is False:
        return "conflict", ev
    return ("ok" if ok else "unresolved"), ev


def age_refused(country, row, cards):
    pid, tm = row_club(country, row)
    if not pid:
        return []
    out = []
    for c in cards:
        j = standard_numbers.judge(c, known_club(c) or "", pid, tm, record=False)
        if j["age"] is False:
            out.append((c, f"{j['ev']} (TM {pid})"))
    return out


def settle_by_club(country, row, cards, weak=False):
    seen, uniq = set(), []
    for c in cards:
        if cardfetch.base_id(c["id"]) not in seen:
            seen.add(cardfetch.base_id(c["id"]))
            uniq.append(c)
    pid, tm = row_club(country, row)
    if not pid:
        return None, "row has no Transfermarkt id in pes.db; identity not checked"
    known = [(c, known_club(c) or "") for c in uniq]
    verdicts = {c["id"]: standard_numbers.judge(c, club, pid, tm, strong=not weak, record=False) for c, club in known}
    passed = [(c, club) for c, club in known if verdicts[c["id"]]["ok"]]
    choice = [x for x in passed if verdicts[x[0]["id"]]["club"]] or passed
    listed = "; ".join(f"{c['name']} #{c['id']} {club or 'club unknown'}: {verdicts[c['id']]['ev']}" for c, club in known)
    if len(choice) == 1:
        c, club = choice[0]
        j = verdicts[c["id"]]
        ev = j["ev"] + standard_numbers.record_identity(c, club, pid, tm, j)
        return c, f"{ev} (TM {pid})"
    shown = tm if tm and not clubs.is_unknown(tm) else "unknown"
    return None, f"row TM {pid} club {shown}, cards: {listed}"


def name_owner(country, name, pos):
    override = fetch_game_data.get_manual_override(country, name, position=pos)
    if override:
        return str(override)
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        name_map, ambiguous = load_player_id_map(conn)
    finally:
        conn.close()
    key = fetch_game_data.normalize_name(name)
    if key in ambiguous:
        return "several players"
    return name_map.get(key)


def _tokens(name):
    return set(_core_tokens(name))


def pick_new_name(country, tm_pid, card, pos, avoid):
    info = standard_numbers.tm_profile_sync(tm_pid)
    display, full = info.get("name"), info.get("full_name")
    cands = [display]
    card_name = card["name"]
    if full and _tokens(card_name) <= _tokens(full) or not full and display and _tokens(display) <= _tokens(card_name):
        cands.append(card_name)
    cands.append(full)
    notes = []
    for n in dict.fromkeys(c for c in cands if c):
        if _norm(n) in {_norm(x) for x in avoid}:
            notes.append(f"'{n}' is the clashing name")
            continue
        owner = name_owner(country, n, pos)
        if owner and str(owner) != str(tm_pid):
            notes.append(f"'{n}' maps to pes.db player {owner}")
            continue
        return n, notes
    return None, notes or [f"no Transfermarkt name for {tm_pid}"]


def clash_by_rating(country, row, cards, base):
    seen, uniq = set(), []
    for c in cards:
        if c["id"] not in seen:
            seen.add(c["id"])
            uniq.append(c)
    level = int(float(row["rating"]))
    picks = [c for c in uniq if c["ovr"] == level]
    how = f"OVR {level}"
    if len(picks) != 1:
        exact = []
        for c in picks or uniq:
            new, _entry, err = _efhub_rating(c)
            if not err and round(new, 2) == round(float(row["rating"]), 2):
                exact.append(c)
        if len(exact) != 1:
            return None
        picks, how = exact, f"efHUB rating {float(row['rating']):.2f}"
    card = picks[0]
    a = _relink_or_link(row, card, None, f"same-name clash, card '{card['name']}' identified by {how}", row["name"])
    if a["action"] == "unresolved":
        return None
    return clash_rename(country, row, card, a, base["reason"])


def clash_rename(country, row, card, base, why):
    pid_row = row_player(country, row)
    tm_pid, how = standard_numbers.tm_id_for_card_sync(country, card)
    common = {"old_id": base.get("old_id"), "new_id": card["id"]}
    if not tm_pid:
        return _action("unresolved", row, **common,
                       reason=f"same-name clash ({why}); no club-confirmed Transfermarkt id for card #{card['id']} "
                              f"'{card['name']}': {how}")
    if str(tm_pid) == str(pid_row):
        return None
    new, notes = pick_new_name(country, tm_pid, card, row["position"], [row["name"]])
    if not new:
        return _action("unresolved", row, **common,
                       reason=f"same-name clash: card #{card['id']} is Transfermarkt {tm_pid}, not pes.db player "
                              f"{pid_row}, but no free name ({'; '.join(notes)})")
    club = re.search(r"\bclub .*", how or "")
    a = dict(base)
    a["rename"] = {"to": new, "tm_id": str(tm_pid), "from_pid": pid_row, "card_name": card["name"],
                   "club": club.group(0) if club else how,
                   "card": {k: card[k] for k in ("id", "name", "pos", "ovr") if k in card}}
    a["seed"] = True
    a["reason"] = f"{base['reason']}; '{row['name']}' resolves to pes.db player {pid_row}, card is Transfermarkt {tm_pid}"
    return a


def sync_existing(country, dry_run=True, out=None, verbose=False):
    rows = load_standard_rows(country)
    cache = load_card_cache()
    aliases = load_aliases(country)
    counts = file_names(country, rows)
    shared = {k for k, n in counts.items() if n > 1}
    lists = {}
    plan = []
    stopped = None
    claimed = {str(e["id"]) for k, e in cache.items() if k.startswith(f"{country}|") and e.get("id")}
    later = []
    for second, batch in enumerate((rows, later)):
        for row in batch:
            if stopped:
                a = _action("unresolved", row, reason=f"not checked: {stopped}")
            else:
                try:
                    if not second and _card_off_list(country, row, cache, lists):
                        later.append(row)
                        continue
                    a = _plan_row(country, row, cache, aliases, lists, shared=shared, claimed=claimed)
                    if a.get("new_id"):
                        claimed.add(str(a["new_id"]))
                except (cardfetch.Unavailable, efhub.Blocked, standard_numbers.Blocked) as exc:
                    site = {cardfetch.Unavailable: "pesdb", efhub.Blocked: "efHUB"}.get(type(exc), "Transfermarkt")
                    stopped = f"{site} unavailable ({exc})"
                    a = _action("unresolved", row, reason=f"not checked: {stopped}")
            plan.append(a)
            if out:
                for line in format_action(a, verbose):
                    out(line)
    return plan


def _card_off_list(country, row, cache, lists):
    hit = cache.get(card_key(country, row["name"], row["position"], "Standard", float(row["rating"]))) or {}
    cid = str(hit.get("id") or "")
    if not cid or hit.get("type", "Standard") != "Standard":
        return False
    cards, _info = _nation_list(country, row["position"], lists)
    return cid not in {c["id"] for c in cards} and not _moved_card(country, cid, row["position"], lists)


def _action(kind, row, **extra):
    return {"action": kind, "line": row["line"], "name": row["name"], "pos": row["position"],
            "rating": round(float(row["rating"]), 2), **extra}


_GONE = set()


def _gone_note(card, why):
    if str(card["id"]) in _GONE:
        return
    _GONE.add(str(card["id"]))
    print(f"  {'lists':<10} cached card #{card['id']} '{card['name']}' no longer on the Standard list ({why}): "
          f"skipped", flush=True)


def current_cards(country, cards, pos=None):
    out = []
    for c in cards:
        status, cur, why = cardfetch.list_status(country, c["id"])
        if status in ("unavailable", "missing"):
            _gone_note(c, why)
            continue
        if cur:
            c = {**c, "pos": cur["pos"], "ovr": cur["ovr"], "max": cur.get("max", cur["ovr"])}
        if pos and c["pos"] != pos:
            continue
        out.append(c)
    return out


def current_iter(country, cards, positions):
    seen = set()
    for c in cards:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        for cur in current_cards(country, [c]):
            if cur["pos"] in positions and cur.get("type", "Standard") == "Standard":
                yield cur


def _nation_list(country, pos, lists):
    if pos not in lists:
        lists[pos] = cardfetch.standard_cards(country, pos)
    cards, info = lists[pos]
    return current_cards(country, cards, pos), info


def tm_name_variants(country, row, query):
    pid = row_player(country, row)
    tm = standard_numbers.club_entry(pid) or {} if pid else {}
    out = []
    for n in (tm.get("name"), tm.get("full_name")):
        if not n:
            continue
        out.append(n)
        toks = n.split()
        if len(toks) > 2:
            out += [f"{toks[0]} {t}" for t in toks[1:]]
    seen = {_norm(query)}
    return [n for n in out if not (_norm(n) in seen or seen.add(_norm(n)))]


def _sources(query, pos, nation_cards, country, row=None):
    yield "nation Standard list", nation_cards, False, query
    for alt in (tm_name_variants(country, row, query) if row else []):
        yield f"nation Standard list under Transfermarkt name '{alt}'", nation_cards, False, alt
    for term in cardfetch.search_terms(query):
        found = cardfetch.cached_search(term, pos, "standard")[0]
        yield f"name search '{term}'", current_cards(country, found, pos), True, query


def _unavailable_old_id(query, pos, old_id):
    for term in cardfetch.search_terms(query):
        for where in (pos, None):
            gone, _info = cardfetch.cached_search(term, where, "unavailable")
            if any(c["id"] == old_id for c in gone):
                return f"old id listed as unavailable (search '{term}')"
    return None


def _unavailable_by_name(country, row, query, pos, rating):
    notes = []
    for term in cardfetch.search_terms(query):
        for where in (pos, None):
            gone, _info = cardfetch.cached_search(term, where, "unavailable")
            found = match_card(gone, query, pos, rating)
            label = f"search '{term}'{' ' + pos if where else ''}"
            if found.get("ambiguous"):
                notes.append(f"unavailable {label}: {found['ambiguous']}")
                continue
            card = found.get("card")
            if not card:
                continue
            ok, ev = club_check(country, row, card)
            if ok is False:
                notes.append(f"unavailable #{card['id']} '{card['name']}' rejected: {ev}")
                continue
            return card, f"unavailable {label}, {found['how']} '{card['name']}'; {ev}", notes
    return None, None, notes


def _rate_cached(country, row, hit, card, card_id, why, query):
    gap = abs(card["ovr"] - int(float(row["rating"])))
    if hit.get("approx") and gap > 1:
        ok, age_ok, ev = approx_check(country, row, card)
        approx = f"the cached id is an approximate match (OVR {card['ovr']} vs {float(row['rating']):.2f})"
        if age_ok is False:
            return {"conflict": f"{why}, but {approx} and the ages conflict, so it is not linked: {ev}"}
        if not ok:
            return _action("unresolved", row, old_id=card_id, reason=f"{why}, but {approx} and not confirmed: {ev}")
        why = f"{why}; approximate cached id confirmed, {ev}"
    a = _rate(row, card, card_id, why, query)
    a["card"] = card
    return a


def _plan_row(country, row, cache, aliases, lists, shared=(), claimed=frozenset()):
    a = _plan_row_by_name(country, row, cache, aliases, lists, shared, claimed)
    cards = a.pop("clash_cards", None)
    if cards:
        a.pop("card", None)
        return clash_by_rating(country, row, cards, a) or a
    if _norm(row["name"]) in shared and a["action"] in ("ok", "rating", "link") and a.get("new_id") \
            and not a.get("rename"):
        card = a.pop("card", None)
        if card:
            ok, ev = club_check(country, row, card)
            if ok is False:
                return clash_rename(country, row, card, a, ev) or a
    a.pop("card", None)
    return a


def _plan_row_by_name(country, row, cache, aliases, lists, shared=(), claimed=frozenset()):
    name, pos, rating = row["name"], row["position"], float(row["rating"])
    query = aliases.get(_norm(name), name)
    hit = cache.get(card_key(country, name, pos, "Standard", rating)) or {}
    old_id = str(hit["id"]) if hit.get("id") and hit.get("type", "Standard") == "Standard" else None
    nation_cards, info = _nation_list(country, pos, lists)
    weak_hints = []

    by_id = {c["id"]: c for c in nation_cards}
    conflicts, refused, cached_conflict = [], set(), False
    if old_id and old_id in by_id:
        a = _rate_cached(country, row, hit, by_id[old_id], old_id, "cache id on nation Standard list", query)
        if "conflict" not in a:
            return _prefer_best(country, row, a, lists)
        conflicts.append(a["conflict"])
        refused.add(old_id)
        cached_conflict, old_id = True, None
    moved = _moved_card(country, old_id, pos, lists) if old_id and old_id not in by_id else None
    holder = _other_holder(country, cache, old_id, moved["pos"], card_key(country, name, pos, "Standard", rating)) \
        if moved else None
    if holder:
        conflicts.append(f"cached card #{old_id} is now a {moved['pos']} card held by the {holder} row, so this "
                         f"row's cached link was a duplicate")
        refused.add(old_id)
        cached_conflict, old_id, moved = True, None, None
    if moved:
        a = _rate_cached(country, row, hit, moved, old_id, f"cache id on nation Standard {moved['pos']} list", query)
        if "conflict" not in a:
            return _prefer_best(country, row, a, lists)
        conflicts.append(a["conflict"])
        refused.add(old_id)
        cached_conflict, old_id = True, None
    tm_step = True
    for where, cards, searched, q in _sources(query, pos, nation_cards, country, row):
        if searched and tm_step:
            tm_step = False
            a = _by_tm_player(country, row, nation_cards, hit, refused, claimed, old_id, query)
            if a:
                return _after_conflict(a, "; ".join(conflicts))
        cards = [c for c in cards if c["id"] not in refused]
        if searched and old_id and old_id in {c["id"] for c in cards}:
            card = next(c for c in cards if c["id"] == old_id)
            a = _rate_cached(country, row, hit, card, old_id,
                             f"cache id found by {where} (listed outside nation list)", query)
            if "conflict" not in a:
                return a
            conflicts.append(a["conflict"])
            refused.add(old_id)
            cached_conflict, old_id = True, None
            cards = [c for c in cards if c["id"] not in refused]
        while True:
            conflict = "; ".join(conflicts)
            back = hit if cached_conflict else None
            found = match_card(cards, q, pos, rating)
            if not found.get("card"):
                aged = age_refused(country, row, found.get("cards") or [])
                if not aged:
                    break
                for c, ev in aged:
                    conflicts.append(f"#{c['id']} ({where}, '{c['name']}') refused, the ages conflict: {ev}")
                    refused.add(c["id"])
                cards = [c for c in cards if c["id"] not in refused]
                continue
            card = found["card"]
            where_how = f"{where}, {found['how']} '{card['name']}'"
            verdict, ev = identity_gate(country, row, card)
            if verdict == "conflict":
                conflicts.append(f"#{card['id']} ({where_how}) refused, the ages conflict: {ev}")
                refused.add(card["id"])
                cards = [c for c in cards if c["id"] not in refused]
                continue
            if verdict != "ok":
                label = "relink to" if old_id else "replacement" if conflict else "new link to"
                a = _action("unresolved", row, old_id=old_id, new_id=card["id"],
                            reason=f"{label} #{card['id']} ({where_how}) not confirmed: {ev}")
                return _after_conflict(a, conflict, back)
            a = _relink_or_link(row, card, old_id, where_how, q, club=ev)
            a["card"] = card
            return _after_conflict(a, conflict)
        if found.get("cards"):
            picked, ev = settle_by_club(country, row, found["cards"], weak=not found.get("ambiguous"))
            if picked:
                kind = "ambiguous" if found.get("ambiguous") else "weak"
                a = _relink_or_link(row, picked, old_id, f"{where}, {kind} name match settled by club '{picked['name']}'",
                                    q, club=ev)
                return _after_conflict(a, conflict)
            if found.get("ambiguous"):
                prefix = "ambiguous on nation Standard list" if not searched else f"ambiguous in {where}"
                rejected = ev.startswith("row TM") and " club unknown," not in ev
                clash = found["cards"] if (_norm(name) in shared or rejected) and not old_id and not conflict else None
                a = _action("unresolved", row, old_id=old_id, reason=f"{prefix}: {found['ambiguous']}; {ev}",
                            clash_cards=clash)
                return _after_conflict(a, conflict, back)
            weak_hints.append(f"{'nation list' if not searched else where.replace('name search', 'search')}: "
                              f"{found['weak']} ({ev})")

    truncated = " (nation list truncated)" if info.get("truncated") else ""
    others = f"; other players refused: {'; '.join(conflicts)}" if conflicts else ""
    copy = find_copy(country, row, nation_cards, claimed, refused)
    if copy:
        card, why = copy
        a = _relink_or_link(row, card, old_id, f"nation Standard list, '{card['name']}' {why}", query)
        a["card"] = card
        return _after_conflict(a, "; ".join(conflicts))
    if old_id:
        support = _unavailable_old_id(query, pos, old_id)
        if support:
            brief = f"no Standard {pos} card{truncated} (card #{old_id} listed unavailable)"
            return _action("remove", row, old_id=old_id, brief=brief,
                           reason=f"card #{old_id} not on nation Standard {pos} list{truncated} and no Standard "
                                  f"{pos} card for the player in a cross-nationality name search; {support}{others}")
    reissue = find_reissue(country, row, nation_cards, claimed, cache)
    if reissue:
        card, why = reissue
        gone = f"card #{old_id} is not on the nation Standard {pos} list" if old_id else \
            f"no Standard {pos} card of the player on the nation list"
        return _action("remove", row, old_id=old_id,
                       brief=f"card re-issued as data-only '{card['name']}' #{card['id']} (not selectable)",
                       reason=f"{gone}{truncated}; the game keeps it as data-only card #{card['id']} "
                              f"'{card['name']}' ({why}), which cannot be picked{others}")
    if conflicts:
        hints = f"; possible: {'; '.join(weak_hints)}" if weak_hints else ""
        gone = str(hit["id"]) if cached_conflict else old_id
        return _action("unresolved", row, old_id=gone,
                       reason=f"{'; '.join(conflicts)}; no other Standard {pos} card of the player found{hints}")
    if weak_hints:
        return _action("unresolved", row, old_id=old_id,
                       reason="no confident name match; possible: " + "; ".join(weak_hints)
                       + " (add a card_names.json alias to confirm)")
    if old_id:
        return _action("unresolved", row, old_id=old_id,
                       reason=f"card #{old_id} not found on pesdb under this name, as Standard or unavailable"
                              f"{truncated}; likely a name mismatch, so not removed (add a card_names.json alias)")
    card, why, notes = _unavailable_by_name(country, row, query, pos, rating)
    if card:
        return _action("remove", row, old_id=card["id"],
                       brief=f"no Standard {pos} card{truncated} (unavailable card #{card['id']} '{card['name']}')",
                       reason=f"no cached card id and no Standard {pos} card on the nation list or in a name "
                              f"search; {why}")
    extra = f"; {'; '.join(notes)}" if notes else ""
    return _action("unresolved", row,
                   reason=f"no Standard {pos} card matches the name on the nation list or in a name search, and no "
                          f"unavailable card either (no cached card id, so not removed){extra}")


REISSUE_OVR_GAP = 1


def _row_facts(country, row):
    pid = row_player(country, row)
    if not pid:
        return None, {}
    seen = standard_numbers.ROSTER_FACTS.get(str(pid))
    if seen and seen.get("born"):
        return pid, {"by": identity.birth_year(seen["born"]), "height": seen.get("height"), "foot": seen.get("foot")}
    tm = standard_numbers.club_entry(pid) or {}
    if tm.get("age") is not None and tm.get("t"):
        year = int(tm["t"][:4])
        return pid, {"by_range": (year - tm["age"] - 1, year - tm["age"]), "height": tm.get("height")}
    return pid, {}


def _facts_conflict(fp, facts):
    if fp.get("by") is not None:
        if facts.get("by") is not None and facts["by"] != fp["by"]:
            return f"born {facts['by']} on Transfermarkt, card says {fp['by']}"
        lo_hi = facts.get("by_range")
        if lo_hi and not lo_hi[0] <= fp["by"] <= lo_hi[1]:
            return f"Transfermarkt age implies born {lo_hi[0]}-{lo_hi[1]}, card says {fp['by']}"
    foot = (facts.get("foot") or "").lower()
    if foot in ("left", "right") and (fp.get("foot") or "") in ("left", "right") and foot != fp["foot"]:
        return f"{foot} foot on Transfermarkt, {fp['foot']} on the card"
    if facts.get("height") and fp.get("height") and abs(facts["height"] - fp["height"]) > identity.HEIGHT_TOLERANCE:
        return f"{facts['height']} cm on Transfermarkt, {fp['height']} cm on the card"
    return None


def find_reissue(country, row, nation_cards, claimed, cache):
    level = int(float(row["rating"]))
    cands = [c for c in nation_cards if str(c["id"]) not in claimed and abs(c["ovr"] - level) <= REISSUE_OVR_GAP
             and c.get("type", "Standard") == "Standard" and c["pos"] == row["position"]]
    if not cands:
        return None
    pid, facts = _row_facts(country, row)
    others = {}
    for k, e in cache.items():
        parts = k.split("|")
        if len(parts) >= 4 and parts[0] == country and _norm(parts[1]) == _norm(row["name"]) and e.get("id") \
                and parts[2] != row["position"]:
            others[str(e["id"])] = {"pid": pid, "name": parts[1], "pos": parts[2], "ovr": e.get("ovr"),
                                    "via": "another row of the player"}
    prof, semi = set(_split(row["proficient_positions"])), set(_split(row["semiproficient_positions"]))
    found = []
    for c in cands:
        try:
            entry = efhub.cached_entry(c["id"], ovr=c["ovr"], need_positions=True, pos=c["pos"], need_status=True)
        except efhub.Blocked:
            raise
        except efhub.EfhubError:
            continue
        if not efhub.data_only(entry):
            continue
        fp = standard_numbers.card_fp(c)
        if fp is None:
            continue
        conflict = _facts_conflict(fp, facts)
        if conflict:
            continue
        exact = round(fp["rating"], 2) == round(float(row["rating"]), 2) and set(fp["prof"]) == prof \
            and set(fp["semi"]) == semi
        same = next((k for cid, k in others.items() if cid != str(c["id"])
                     and (kfp := standard_numbers._known_fp(cid, k, fp)) and identity.same_player(fp, kfp)), None)
        if exact:
            found.append((c, f"same rating {fp['rating']:.2f} and positions as the row; {identity.fp_text(fp)}"))
        elif same:
            found.append((c, f"same efHUB player as the {same['pos']} card of {same['name']}: {identity.fp_text(fp)}"))
    return found[0] if len(found) == 1 else None


def find_copy(country, row, nation_cards, claimed, refused):
    level = int(float(row["rating"]))
    cands = [c for c in nation_cards if str(c["id"]) not in claimed and c["id"] not in refused
             and abs(c["ovr"] - level) <= REISSUE_OVR_GAP and c.get("type", "Standard") == "Standard"
             and c["pos"] == row["position"]]
    if not cands:
        return None
    pid, facts = _row_facts(country, row)
    if not pid or (facts.get("by") is None and not facts.get("by_range")):
        return None
    prof, semi = set(_split(row["proficient_positions"])), set(_split(row["semiproficient_positions"]))
    found = []
    for c in cands:
        try:
            entry = efhub.cached_entry(c["id"], ovr=c["ovr"], need_positions=True, pos=c["pos"], need_status=True)
        except efhub.Blocked:
            raise
        except efhub.EfhubError:
            continue
        if efhub.data_only(entry):
            continue
        fp = standard_numbers.card_fp(c)
        if fp is None or _facts_conflict(fp, facts):
            continue
        if round(fp["rating"], 2) == round(float(row["rating"]), 2) and set(fp["prof"]) == prof \
                and set(fp["semi"]) == semi:
            found.append((c, f"same rating {fp['rating']:.2f} and positions as the row, and the card fits "
                             f"Transfermarkt {pid}: {identity.fp_text(fp)}"))
    return found[0] if len(found) == 1 else None


def _cached_lists(country, lists):
    for cards, _info in lists.values():
        yield current_cards(country, cards)
    for hit in cardfetch.list_entries(f"standard|{cardfetch.norm(country)}|").values():
        if cardfetch.list_fresh(hit):
            yield current_cards(country, hit["cards"])


def _by_tm_player(country, row, nation_cards, hit, refused, claimed, old_id, query):
    pid = row_player(country, row)
    if not pid:
        return None
    own = str(hit.get("id") or "")
    taken = set(refused) | {c for c in claimed if c != own}
    cands = []
    for c in nation_cards:
        e = standard_numbers.load_entry(c["id"]) if c["id"] not in taken else None
        if e and str(e.get("tm_id") or "") == str(pid) and standard_numbers._entry_valid(e):
            cands.append(c)
    if not cands:
        return None
    where = f"nation Standard list, card identified earlier as the row's Transfermarkt player {pid}"
    ev = None
    if len({cardfetch.base_id(c["id"]) for c in cands}) > 1:
        card, ev = settle_by_club(country, row, cands)
        if not card:
            return None
    else:
        card = cands[0]
    a = _relink_or_link(row, card, old_id, f"{where} '{card['name']}'", query, club=ev)
    a["card"] = card
    return a


def _other_holder(country, cache, card_id, card_pos, own_key):
    for k, e in cache.items():
        parts = k.split("|")
        if k != own_key and parts[0] == country and len(parts) > 2 and parts[2] == card_pos \
                and str(e.get("id")) == str(card_id):
            return f"{parts[1]} {card_pos}"
    return None


def _moved_card(country, card_id, pos, lists):
    for cards in _cached_lists(country, lists):
        for c in cards:
            if c["id"] == card_id and c.get("type", "Standard") == "Standard" and c["pos"] != pos:
                return c
    new = _efhub_main(card_id)
    if not new or new == pos:
        return None
    cards, _info = _nation_list(country, new, lists)
    return next((c for c in cards if c["id"] == card_id and c.get("type", "Standard") == "Standard"), None)


def _efhub_main(card_id):
    try:
        entry = efhub.cached_entry(card_id, need_positions=True)
    except efhub.Blocked:
        raise
    except efhub.EfhubError:
        return None
    return main_position(entry.get("prof"), None)


def _cached_efhub(card):
    e = efhub.load_cache().get(str(int(card["id"])))
    if not e or efhub._entry_due(e, card["ovr"], date.today(), card.get("pos")):
        return None
    if not (isinstance(e.get("prof"), list) and isinstance(e.get("semi"), list)):
        return None
    return e


def _cached_tm_age(country, row):
    pid = row_player(country, row)
    if not pid or not str(pid).isdigit():
        return None
    return (standard_numbers.club_entry(pid) or {}).get("age")


def _prefer_best(country, row, a, lists):
    card = a.get("card")
    if a["action"] == "unresolved" or not card or a.get("new_rating") is None:
        return a
    mine = _cached_efhub(card)
    if not mine:
        return a
    best, best_entry, tm_age = None, None, False
    seen = {card["id"]}
    for cards in _cached_lists(country, lists):
        for c in cards:
            if c["id"] in seen or c.get("type", "Standard") != "Standard" or c["pos"] != card["pos"] \
                    or cardfetch.norm(c["name"]) != cardfetch.norm(card["name"]):
                continue
            seen.add(c["id"])
            e = _cached_efhub(c)
            if not e or None in (e.get("age"), mine.get("age")) or not clubs.age_matches(e["age"], mine["age"]):
                continue
            if tm_age is False:
                tm_age = _cached_tm_age(country, row)
            if tm_age is not None and not clubs.age_matches(e["age"], tm_age):
                continue
            if round(float(e["rating"]), 2) > round(float(best_entry["rating"] if best else a["new_rating"]), 2):
                best, best_entry = c, e
    if not best:
        return a
    b = _relink_entry(row, best, a.get("new_id"), best_entry,
                      f"higher-rated Standard card of the same player (#{a.get('new_id')} is "
                      f"{a['new_rating']:.2f}; same pesdb name, efHUB age {best_entry.get('age')})")
    b["card"] = best
    return b


def _relink_entry(row, card, old_id, entry, why):
    common = {"old_id": old_id, "new_id": card["id"], "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard"), "new_rating": round(float(entry["rating"]), 2)}
    common.update(positions_change(row, entry))
    pos = main_position(entry.get("prof"), card["pos"])
    if pos != row["position"]:
        common["new_pos"] = pos
    return _action("relink", row, **common, reason=why)


def relink_text(a):
    head = f"relinked {a['name']}"
    if a.get("new_pos"):
        head += f" {a['pos']} -> {a['new_pos']}"
    if str(a.get("old_id") or "") == str(a["new_id"]):
        how = f"card #{a['new_id']}, position changed in an update"
    elif a.get("old_id"):
        how = f"card #{a['old_id']} -> #{a['new_id']}"
    else:
        how = f"card #{a['new_id']}"
    return f"{head} ({how}), rating {a['rating']:.2f} -> {a['new_rating']:.2f}"


def _after_conflict(a, conflict, hit=None):
    if not conflict:
        return a
    if hit is not None:
        a["old_id"] = str(hit["id"])
    a["reason"] = f"{conflict}; {a['reason']}"
    return a


def _name_note(query, card):
    if cardfetch.name_score(query, card["name"]) or cardfetch.loose_score(query, card["name"]):
        return ""
    return f"; pesdb name '{card['name']}' does not match"


def _efhub_rating(card):
    try:
        entry = _efhub_entry(card)
    except efhub.Blocked:
        raise
    except efhub.EfhubError as exc:
        return None, None, exc
    return float(entry["rating"]), entry, None


def _split(text):
    return [p for p in text.split(",") if p]


def main_position(prof, fallback):
    return prof[0] if isinstance(prof, list) and prof and prof[0] in cardfetch.POSITIONS else fallback


def positions_change(row, entry):
    if not (isinstance(entry.get("prof"), list) and isinstance(entry.get("semi"), list)):
        return {}
    prof, semi = _split(row["proficient_positions"]), _split(row["semiproficient_positions"])
    if set(prof) == set(entry["prof"]) and set(semi) == set(entry["semi"]):
        return {}
    return {"old_prof": prof, "old_semi": semi, "new_prof": list(entry["prof"]), "new_semi": list(entry["semi"])}


def _rate(row, card, card_id, why, query):
    new, entry, err = _efhub_rating(card)
    common = {"old_id": card_id, "new_id": card_id, "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard")}
    if isinstance(err, efhub.DataOnly):
        return _action("remove", row, old_id=card_id, brief=f"card #{card_id} is data-only (not selectable)",
                       reason=f"{err}; {why}")
    if err:
        return _action("unresolved", row, **common, reason=f"{why}; efHUB rating failed: {err}")
    common.update(positions_change(row, entry))
    note = _name_note(query, card)
    pos = main_position(entry.get("prof"), card.get("pos"))
    if pos and pos != row["position"]:
        source = "" if pos == card.get("pos") else f"; efHUB lists it as {pos}, pesdb's cached list as {card['pos']}"
        return _action("relink", row, **common, new_rating=round(new, 2), new_pos=pos,
                       reason=f"card #{card_id} is now a Standard {pos} card (position changed in an "
                              f"update{source}); {why}{note}")
    if round(new, 2) != round(float(row["rating"]), 2):
        return _action("rating", row, **common, new_rating=round(new, 2), reason=f"efHUB rating; {why}{note}")
    return _action("ok", row, **common, new_rating=round(new, 2), reason=f"{why}{note}")


def _relink_or_link(row, card, old_id, where, query, club=None):
    new, entry, err = _efhub_rating(card)
    where = f"{where}; {club}" if club else where
    common = {"old_id": old_id, "new_id": card["id"], "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard")}
    if isinstance(err, efhub.DataOnly):
        return _action("remove", row, old_id=old_id, brief=f"only a data-only {row['position']} card "
                                                           f"(#{card['id']}, not selectable)",
                       reason=f"{where}; {err}")
    if err:
        return _action("unresolved", row, **common, reason=f"{where}; efHUB rating failed: {err}")
    common.update(positions_change(row, entry))
    common["new_rating"] = round(new, 2)
    pos = main_position(entry.get("prof"), card["pos"])
    if pos != row["position"]:
        common["new_pos"] = pos
    changed = round(new, 2) != round(float(row["rating"]), 2)
    if old_id:
        return _action("relink", row, **common,
                       reason=f"cached card #{old_id} is not a Standard {row['position']} card any more; "
                              f"same player found on {where}")
    kind = "rating" if changed else "link"
    why = f"no cached card id; linked via {where}"
    return _action(kind, row, **common, seed=True, reason=f"efHUB rating; {why}" if changed else why)


def format_positions_change(a):
    fmt = efhub.format_positions
    return (f"  {'standard':<10} positions {a['name']} ({a['pos']}): {fmt(a['old_prof'])} {fmt(a['old_semi'])} -> "
            f"{fmt(a['new_prof'])} {fmt(a['new_semi'])}")


def format_rename(a):
    r = a["rename"]
    return f"  {'standard':<10} renamed {a['name']} -> {r['to']} (Transfermarkt {r['tm_id']}, {r['club']})"


def format_action(a, verbose=False):
    lines = _format_action(a, verbose)
    if a.get("rename"):
        lines.insert(0, format_rename(a))
    if a.get("new_prof") is not None:
        lines.append(format_positions_change(a))
    return lines


def _format_action(a, verbose=False):
    head = f"{a['name']} ({a['pos']} {a['rating']:.2f})"
    kind = a["action"]
    if kind in ("link", "ok") and not verbose:
        return []
    detail = a["reason"]
    if kind == "rating":
        body = f"rating {a['name']} ({a['pos']}) {a['rating']:.2f} -> {a['new_rating']:.2f}"
        detail = f"#{a['new_id']} OVR {a['ovr']}; {a['reason']}"
    elif kind == "relink" and (a.get("new_pos") or str(a.get("old_id")) == str(a["new_id"])):
        body = relink_text(a)
        detail = f"OVR {a['ovr']}; {a['reason']}"
    elif kind == "relink":
        body = f"relink {head} #{a['old_id']} -> #{a['new_id']}, rating -> {a['new_rating']:.2f}"
        detail = f"OVR {a['ovr']}; {a['reason']}"
    elif kind == "remove":
        body = f"remove {head}: {a['brief']}"
    elif kind in ("link", "ok"):
        return [f"  {'standard':<10} {kind} {head} #{a['new_id']} OVR {a['ovr']}: {a['reason']}"]
    else:
        old = f" #{a['old_id']}" if a.get("old_id") else ""
        return [f"  {'standard':<10} ! unresolved {head}{old}: {a['reason']}"]
    lines = [f"  {'standard':<10} {body}"]
    if verbose:
        lines.append(f"  {'':<10}   {detail}")
    return lines


BENCH = dict(squad_sim.BENCH_GROUPS)
INTERRUPTS = (cardfetch.Unavailable, efhub.Blocked, standard_numbers.Blocked)
SLIM_KEYS = ("name", "position", "rating", "card_type", "recent", "proficient_positions",
             "semiproficient_positions", "jersey")


def memory_db():
    src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    mem = sqlite3.connect(":memory:", isolation_level=None)
    try:
        src.backup(mem)
    finally:
        src.close()
    return mem


def planned_file_rows(country, plan):
    by_line = {a["line"]: a for a in plan}
    rows = []
    with open(resolve_players_file(country), encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            ok, data = parse_line(text, n)
            if not ok:
                raise ValueError(data["error"])
            a = by_line.get(n)
            if a and a["action"] == "remove":
                continue
            if a and a["action"] in ("rating", "relink", "link") and a.get("new_rating") is not None:
                data = {**data, "rating": a["new_rating"]}
            if a and a.get("new_prof") is not None:
                data = {**data, "proficient_positions": ",".join(a["new_prof"]),
                        "semiproficient_positions": ",".join(a["new_semi"])}
            if a and a.get("rename"):
                data = {**data, "name": a["rename"]["to"]}
            if a and a.get("new_pos"):
                data = {**data, "position": a["new_pos"]}
            rows.append((n, data))
    return rows


def load_memory_game_data(conn, country, rows):
    name_map, ambiguous = load_player_id_map(conn)
    prepared = []
    for n, data in rows:
        pid = resolve_row_id(conn, country, data, name_map, ambiguous, n)
        prepared.append((country, pid, data["position"], data["rating"], 1 if data["recent"] else 0,
                         data["card_type"], data["proficient_positions"], data["semiproficient_positions"]))
    replace_country_game_data(conn, country, prepared)
    return {n: str(p[1]) for (n, _d), p in zip(rows, prepared)}


def set_player_name(pid, name):
    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        with conn:
            if conn.execute("SELECT 1 FROM players WHERE player_id = ?", (str(pid),)).fetchone():
                conn.execute("UPDATE players SET name = ? WHERE player_id = ?", (name, str(pid)))
            else:
                conn.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (str(pid), name))
    finally:
        conn.close()


def prepare_renames(country, plan, out=print):
    for a in plan:
        r = a.get("rename")
        if not r:
            continue
        status, nums, note = standard_numbers.numbers_for_pid_sync(country, r["card"], r["tm_id"])
        set_player_name(r["tm_id"], r["to"])
        r["numbers"] = list(nums)
        shown = "/".join(nums) if nums else f"{status or 'not fetched'}: {note}"
        out(f"  {'standard':<10} numbers {r['to']} [{r['tm_id']}] {shown}")


def _slim(occ):
    return None if occ is None else {k: occ[k] for k in SLIM_KEYS if k in occ}


def target_key(t):
    b = t["before"] or {}
    kind = "upgrade" if t.get("upgrade") else "worse"
    return f"{kind}|{t['squad']}|{t['section']}|{t['slot']}|{b.get('name')}|{b.get('position')}|{b.get('rating')}"


def make_target(w, ref_sim, origin):
    t = {k: w[k] for k in ("squad", "section", "slot", "reason")}
    t.update(before=_slim(w["before"]), after=_slim(w["after"]), origin=origin)
    if w["section"] != "wildcard":
        sq = next(s for s in ref_sim["squads"] if s["name"] == w["squad"])
        t["compact"] = bool(sq["compact_bench"])
        t["ref"] = [{"slot": s["slot"], "occupant": _slim(s["occupant"])} for s in sq[w["section"]]]
    return t


def _squad(sim, name):
    return next((s for s in sim["squads"] if s["name"] == name), None)


def special_wildcard(t, sim):
    if t["section"] != "wildcard":
        return None
    cur = (_squad(sim, t["squad"]) or {}).get("wildcards") or []
    i = int(t["slot"][4:]) - 1
    occ = cur[i] if i < len(cur) else None
    return occ if occ is not None and not squad_sim._standard(occ) else None


def still_worse(t, sim):
    sq = _squad(sim, t["squad"])
    if sq is None:
        return False
    if t["section"] == "wildcard":
        i = int(t["slot"][4:]) - 1
        cur = sq["wildcards"] or []
        if i >= 1 + squad_sim._vacancies(sq):
            return False
        return i >= len(cur) or cur[i]["rating"] < t["before"]["rating"]
    if t["section"] == "starters":
        cur, rank = sq["starters"], squad_sim.starter_rank
    else:
        cur = sq["substitutes"] or []
        rank = squad_sim.bench_rank if t.get("compact") else squad_sim.sub_rank
    b = t["before"]
    found = squad_sim._compare_section(t["squad"], t["section"], t["ref"], cur, rank)
    return any(f["slot"] == t["slot"] and f["before"]["name"] == b["name"]
               and f["before"]["position"] == b["position"] for f in found)


def _same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return a["name"] == b["name"] and a["position"] == b["position"] and a["rating"] == b["rating"]


def still_open(t, sim):
    if not t.get("upgrade"):
        return still_worse(t, sim)
    sq = _squad(sim, t["squad"])
    if sq is None:
        return False
    b = t["before"]
    if t["section"] == "wildcard":
        i = int(t["slot"][4:]) - 1
        cur = sq["wildcards"] or []
        if i >= 1 + squad_sim._vacancies(sq):
            return False
        return _same(cur[i] if i < len(cur) else None, b)
    slots = [s for s in sq[t["section"]] or [] if s["slot"] == t["slot"]]
    if any(_same(s["occupant"], b) for s in slots):
        return True
    return any(_reopen_upgrade(t, s["occupant"], sq) for s in slots)


def _reopen_upgrade(t, occ, sq):
    if occ is None or squad_sim._standard(occ):
        return False
    compact = t["section"] == "substitutes" and bool(sq["compact_bench"])
    reason = upgrade_reason(t["section"], t["slot"], occ, compact)
    if reason is None:
        return False
    slim = _slim(occ)
    t.update(before=slim, after=slim, reason=f"upgrade: {reason}")
    return True


def upgrade_reason(section, label, occ, compact):
    if occ is None:
        return "VACANT"
    if section == "substitutes" and compact:
        rank = squad_sim.bench_rank(occ, label)
        if rank == 0 and not squad_sim._standard(occ):
            return None
        return f"bench rank {rank}, {occ['rating']:.2f}"
    if squad_sim._standard(occ):
        return f"Standard occupant {occ['rating']:.2f}"
    if section != "substitutes":
        return None
    rank = squad_sim.sub_rank(occ, label)
    if rank == 0:
        return None
    if label in squad_sim.SUB_WING_SLOTS and occ["position"] == "SS":
        return "SS on a wing"
    return f"non-Standard sub rank {rank}"


def upgrade_targets(sim, taken=()):
    taken = {(t["squad"], t["section"], t["slot"], json.dumps(t["after"], sort_keys=True)) for t in taken}
    out = []
    for sq in sim["squads"]:
        for section in ("starters", "substitutes"):
            compact = section == "substitutes" and bool(sq["compact_bench"])
            for s in sq[section] or []:
                occ = s["occupant"]
                reason = upgrade_reason(section, s["slot"], occ, compact)
                if reason is None:
                    continue
                w = {"squad": sq["name"], "section": section, "slot": s["slot"], "reason": f"upgrade: {reason}",
                     "before": occ, "after": occ}
                out.append(w)
        if sq["wildcards"] is not None:
            cur = sq["wildcards"]
            for i in range(1 + squad_sim._vacancies(sq)):
                occ = cur[i] if i < len(cur) else None
                if occ is not None and not squad_sim._standard(occ):
                    continue
                reason = "VACANT" if occ is None else f"wildcard by rating {occ['rating']:.2f}"
                out.append({"squad": sq["name"], "section": "wildcard", "slot": f"WILD{i + 1}",
                            "reason": f"upgrade: {reason}", "before": occ, "after": occ})
    targets = []
    for w in out:
        t = make_target(w, sim, "upgrade")
        t["upgrade"] = True
        if (t["squad"], t["section"], t["slot"], json.dumps(t["after"], sort_keys=True)) in taken:
            continue
        targets.append(t)
    return targets


def _is_card(occ, pid, pos, card_type):
    if not occ or str(occ["player_id"]) != str(pid):
        return False
    return pos is None or (occ["position"] == pos and occ["card_type"] == card_type)


def placements(sim, pid, pos=None, card_type="Standard"):
    out = []
    for i, sq in enumerate(sim["squads"]):
        for sec in ("starters", "substitutes"):
            for s in sq[sec] or []:
                if _is_card(s["occupant"], pid, pos, card_type):
                    out.append((i, sec, s["slot"]))
        for o in sq["wildcards"] or []:
            if _is_card(o, pid, pos, card_type):
                out.append((i, "wildcard", "WILD"))
    return out


def target_positions(t):
    if t["section"] == "wildcard":
        return [None]
    if t.get("compact") and t["section"] == "substitutes":
        return sorted(BENCH[t["slot"]])
    return [t["slot"]]


def verdict(t, places):
    ti = squad_sim.SQUAD_NAMES.index(t["squad"])
    mine = [p for p in places if p[0] <= ti]
    if t["section"] == "wildcard":
        if any(p[0] == ti and p[1] == "wildcard" for p in mine):
            return "made"
        return "elsewhere" if mine else "out"
    labels = {t["slot"]}
    if t.get("compact") and t["section"] == "substitutes":
        labels |= BENCH[t["slot"]]
    if any(p[0] == ti and p[1] != "wildcard" and p[2] in labels for p in mine):
        return "made"
    if all(p[0] == ti and p[1] == "wildcard" for p in mine):
        return "out"
    return "elsewhere"


def filled(t, places):
    if t["section"] == "wildcard":
        return verdict(t, places) == "made"
    ti = squad_sim.SQUAD_NAMES.index(t["squad"])
    labels = {t["slot"]}
    if t.get("compact") and t["section"] == "substitutes":
        labels |= BENCH[t["slot"]]
    return any(p[0] == ti and p[1] == t["section"] and p[2] in labels for p in places)


def landed(t, places, sim):
    return verdict(t, places) == "made" and (filled(t, places) or not still_open(t, sim))


def _where(sim, places):
    if not places:
        return "not selected"
    return ", ".join(f"{sim['squads'][i]['name']} {sec} {slot}" for i, sec, slot in places)


def _short(occ):
    if occ is None:
        return "VACANT"
    return f"{occ['name']} ({occ['position']} {occ['rating']:.2f})"


def short_target(t):
    if t.get("upgrade"):
        return f"{t['squad']} {t['section']} {t['slot']}: {_short(t['before'])} (upgrade)"
    origin = "" if t["origin"] == "baseline" else f" ({t['origin']})"
    return f"{t['squad']} {t['section']} {t['slot']}: {_short(t['before'])} -> {_short(t['after'])}{origin}"


def _club_note(nums):
    return f" ({nums['club']})" if nums.get("club") else ""


def _nums(nums):
    return "/".join(str(n) for n in nums["numbers"]) + _club_note(nums)


def _no_numbers(nums):
    return f"{nums['status'].replace('_', ' ')}: {nums['note']}{_club_note(nums)}"


def describe_target(t):
    head = f"{t['squad']} {t['section']} {t['slot']}"
    brief = squad_sim._brief
    if t.get("upgrade"):
        return f"{head}: {brief(t['before'])} [{t['reason']}] ({t['origin']})"
    return f"{head}: {brief(t['before'])} -> {brief(t['after'])} [{t['reason']}] ({t['origin']})"


def load_pending():
    return cachedb.pending_all()


def save_pending(data):
    cachedb.pending_replace(data)


TIERS = ("main", "proficient", "semi")
MAX_ROUNDS = 8
TIER_NAMES = {"main": "main", "proficient": "proficient", "semi": "semi-proficient"}
TIER_CASE = {"main": "", "proficient": " with {slot} proficient", "semi": " with {slot} semi-proficient"}


def in_tier(kind, slots, prof, semi):
    if kind == "proficient":
        return any(s in prof for s in slots)
    if kind == "semi":
        return any(s in semi for s in slots) and not any(s in prof for s in slots)
    return True


def best_case(kind, card, slots):
    if kind == "proficient":
        return [card["pos"], *slots], []
    if kind == "semi":
        return [card["pos"]], list(slots)
    return [card["pos"]], []


def merge_by_ovr(iters):
    seen = set()
    for c in heapq.merge(*iters, key=lambda c: -c["ovr"]):
        if c["id"] not in seen:
            seen.add(c["id"])
            yield c


class Search:
    verbose = False
    header = None
    probe_as = ""
    row_pids = {}
    rows = ()
    row_card = {}
    plan = ()
    sim = {"squads": [None]}

    def __init__(self, country, plan, dry_run=True, out=print, verbose=False):
        self.country = country
        self.dry_run = dry_run
        self.out = out
        self.verbose = verbose
        self.group = squad_sim.country_group(country)
        self.label = country_display_name(country)
        self.plan = plan
        self.conn = memory_db()
        self.rows = planned_file_rows(country, plan)
        self.row_pids = load_memory_game_data(self.conn, country, self.rows) or {}
        self.unresolved = []
        self.probe_as = ""
        self.aliases = load_aliases(country)
        self.file_ids, self.file_by_pos = self._file_index()
        self.lists = {}
        self.ratings = {}
        self.planned = []
        self.planned_ids = set()
        self.queue = []
        self.seen = set()
        self.incomplete = []
        self.relinked = []
        self.lineup = lineup.latest_lineup(country, quiet=True, reuse_pinned=True)
        self.recent_alts = {}
        if self.lineup:
            profiles, keyed = self._recent_profiles()
            self.recent_alts = lineup.alt_names(country, list(profiles), keyed)
        self.sim = self.simulate()

    def _recent_profiles(self):
        profiles, keyed = {}, {}
        entries = [(r["name"], r["position"], _split(r["proficient_positions"]),
                    _split(r["semiproficient_positions"]), self.row_pids.get(n)) for n, r in self.rows]
        entries += [(p["tm_name"], p["pos"], p["prof"], p["semi"], p["tm_id"]) for p in self.planned]
        for name, pos, prof, semi, pid in entries:
            key = normalize_name(name)
            profile = profiles.setdefault(key, {"name": name, "roles": set()})
            profile["roles"] |= lineup.row_profile(name, [pos, *prof, *semi])["roles"]
            if pid:
                keyed.setdefault(key, set()).add(str(pid))
        return profiles, keyed

    def recent_for(self, pid, card, tm_name, prof, semi, numbers=()):
        same = [bool(r["recent"]) for n, r in self.rows if self.row_pids.get(n) == pid]
        same += [p["recent"] for p in self.planned if p["tm_id"] == pid]
        if same:
            return any(same)
        if not self.lineup:
            return False
        profiles, keyed = self._recent_profiles()
        key = normalize_name(tm_name)
        profile = profiles.setdefault(key, {"name": tm_name, "roles": set()})
        profile["roles"] |= lineup.row_profile(tm_name, [card["pos"], *prof, *semi])["roles"]
        keyed.setdefault(key, set()).add(str(pid))
        mine = lineup.alt_names(self.country, [key], keyed, extra={key: [card["name"]]})
        self.recent_alts[key] = self.recent_alts.get(key, set()) | mine[key]
        confirm = lineup.evidence(self.country, keyed, {key: [int(n) for n in numbers if str(n).isdigit()]})
        result = lineup.match_recent(profiles, self.lineup, self.recent_alts, confirm)
        return bool(result["flags"].get(key))

    def _file_index(self):
        cache = load_card_cache()
        ids = {str(a[k]) for a in self.plan for k in ("old_id", "new_id") if a.get(k)}
        by_line = {a["line"]: a for a in self.plan}
        by_pos = {}
        self.row_card = {}
        for n, r in self.rows:
            hit = cache.get(card_key(self.country, r["name"], r["position"], r["card_type"], r["rating"]))
            if hit and hit.get("id"):
                ids.add(str(hit["id"]))
            a = by_line.get(n) or {}
            if r["card_type"] == "Standard":
                linked = a.get("old_id") if a.get("action") == "unresolved" else a.get("new_id") or a.get("old_id")
                linked = linked or (hit or {}).get("id")
                if linked and (hit or {}).get("type", "Standard") == "Standard":
                    self.row_card[n] = str(linked)
            by_pos.setdefault(r["position"], []).append(r)
        return ids, by_pos

    def simulate(self):
        return squad_sim.simulate(self.conn, self.country, group=self.group)

    def baseline(self):
        folder = os.path.dirname(resolve_players_file(self.country))
        with open(os.path.join(folder, f"{self.country}.txt"), encoding="utf-8") as fh:
            text = fh.read()
        rows = squad_sim.load_players_rows(self.country)
        base = squad_sim.parse_squad_file(text, rows, country=self.country, group=self.group, strict=False)
        cache = load_card_cache()
        for sq in base["squads"]:
            occs = [s["occupant"] for s in sq["starters"] + (sq["substitutes"] or [])] + (sq["wildcards"] or [])
            for occ in occs:
                if occ and not occ["card_type"]:
                    same = self._same_card_row(occ)
                    if same:
                        occ["card_type"], occ["recent"] = "Standard", bool(same["recent"])
                        if self.verbose:
                            self.out(f"  {'baseline':<10} {occ['name']} ({occ['position']} {occ['rating']:.2f}) is "
                                     f"the players-file row {same['name']} ({same['position']} Standard), by player id")
                        continue
                    occ["card_type"], how = self._guess_type(occ, cache)
                    self.out(f"  {'baseline':<10} {occ['name']} ({occ['position']} {occ['rating']:.2f}) is not in "
                             f"the players file; card type {occ['card_type']} ({how})")
        return base

    def _same_card_row(self, occ):
        name_map, ambiguous = load_player_id_map(self.conn)
        try:
            pid = str(resolve_row_id(self.conn, self.country, {"name": occ["name"],
                                               "position": occ["position"]}, name_map, ambiguous, 0))
        except ValueError:
            return None
        hits = [r for n, r in self.rows if r["card_type"] == "Standard" and self.row_pids.get(n) == pid]
        return hits[0] if len(hits) == 1 else None

    def _guess_type(self, occ, cache):
        prefix = f"{self.country}|{_norm(occ['name'])}|{occ['position']}|"
        level = str(int(occ["rating"]))
        groups = {k.split("|")[3] for k in cache
                  if k.startswith(prefix) and k.split("|")[4] in ("", level)}
        if len(groups) == 1:
            group = groups.pop()
            return ("Epic" if group == "EpicBigTime" else group), "from card_cache.json"
        return "Epic", "unknown, ranked as non-Standard"

    def row_pid(self, r):
        return next((self.row_pids.get(n) for n, x in self.rows
                     if x["name"] == r["name"] and x["position"] == r["position"]), None)

    def row_is_card(self, r, pid, card):
        q = self.aliases.get(_norm(r["name"]), r["name"])
        if not (cardfetch.name_score(q, card["name"]) >= 2 or cardfetch.loose_score(q, card["name"]) == 3):
            return False
        if len(cardfetch.norm(q).split()) >= len(cardfetch.norm(card["name"]).split()):
            return True
        tm = (standard_numbers.club_entry(pid) if pid else None) or {}
        names = [n for n in (tm.get("name"), tm.get("full_name")) if n and len(cardfetch.norm(n).split()) > 1]
        return any(cardfetch.name_score(n, card["name"]) >= 2
                   or cardfetch.loose_score(n, card["name"]) == 3 for n in names)

    def in_file(self, card):
        if card["id"] in self.file_ids:
            return f"card #{card['id']} already linked to a players-file row"
        for r in self.file_by_pos.get(card["pos"], []):
            if self.row_is_card(r, self.row_pid(r), card):
                return f"players file has {r['name']} ({r['position']} {r['card_type']} {r['rating']:.2f})"
        return None

    def cards_at(self, positions):
        everywhere = positions == [None]
        want = list(cardfetch.POSITIONS) if everywhere else list(positions)
        for pos in want:
            if pos not in self.lists:
                self.lists[pos] = cardfetch.cached_standard_cards(self.country, pos)
        if all(self.lists[pos] is not None for pos in want):
            cards = sorted((c for pos in want for c in self.lists[pos]), key=lambda c: -c["ovr"])
        else:
            cards = cardfetch.ranked_cards(self.country, None if everywhere else want,
                                           label="all positions" if everywhere else "/".join(want))
        return current_iter(self.country, cards, want)

    def efhub_entry(self, card):
        cid = (str(card["id"]), card.get("pos"), card["ovr"])
        if cid not in self.ratings:
            self.ratings[cid] = _efhub_entry(card)
        e = self.ratings[cid]
        card["pos"] = main_position(e["prof"], card.get("pos"))
        self.ratings[(str(card["id"]), card["pos"], card["ovr"])] = e
        return float(e["rating"]), list(e["prof"]), list(e["semi"])

    def efhub_skip(self, card, exc):
        if not isinstance(exc, efhub.DataOnly):
            self.log(card, "!", "skipped", f"efHUB error: {exc}")
            return
        shown = self.__dict__.setdefault("data_only_seen", set())
        if card["id"] not in shown:
            shown.add(card["id"])
            self.log(card, "-", "skipped", str(exc))

    def free_number(self):
        held = {r[0] for r in self.conn.execute(
            "SELECT DISTINCT j.number FROM jersey j JOIN game_data g ON g.player_id = j.player_id "
            "WHERE g.country = ?", (self.country,))}
        return next(n for n in range(1, 1000) if n not in held)

    def _insert_card(self, pid, card, rating, prof, semi):
        self.conn.execute(
            "INSERT OR REPLACE INTO game_data (country, player_id, position, rating, recent, card_type, "
            "proficient_positions, semiproficient_positions) VALUES (?, ?, ?, ?, 0, 'Standard', ?, ?)",
            (self.country, pid, card["pos"], rating, ",".join(prof), ",".join(semi)))

    def same_person(self, card):
        hit = standard_numbers.load_entry(card["id"]) or {}
        tm_id = str(hit["tm_id"]) if hit.get("tm_id") and hit.get("nation") == self.country else None
        known = set(self.row_pids.values()) | {p["tm_id"] for p in self.planned}
        if tm_id and tm_id in known:
            return tm_id, f"same player as Transfermarkt {tm_id} in the players file"
        if tm_id:
            return None, None
        for (n, r) in self.rows:
            pid = self.row_pids.get(n)
            if pid and self.row_is_card(r, pid, card):
                return pid, f"players file has {r['name']} ({r['position']} {r['card_type']})"
        return None, None

    def multi_squad(self):
        return len(self.sim["squads"]) > 1

    def _row_index(self, n):
        return next(i for i, (m, _r) in enumerate(self.rows) if m == n)

    def standard_rows(self):
        return [(n, r) for n, r in self.rows if r["card_type"] == "Standard"]

    def identity(self, card, pid):
        try:
            tm = tm_club(self.country, pid)
        except standard_numbers.ClubLookupFailed:
            tm = None
        return standard_numbers.judge(card, known_club(card) or "", pid, tm, record=False)

    def _pick_row(self, card, found):
        same_pos = [x for x in found if x[1]["position"] == card["pos"]]
        if same_pos:
            return same_pos[0]
        if self.multi_squad():
            return None
        return found[0]

    def owner(self, card):
        for n, r in self.standard_rows():
            if self.row_card.get(n) == str(card["id"]):
                return n, r, "same card"
        hit = standard_numbers.load_entry(card["id"]) or {}
        tm_id = str(hit["tm_id"]) if hit.get("tm_id") and hit.get("nation") == self.country else None
        if tm_id:
            return self.owner_by_pid(card, tm_id)
        named = []
        for n, r in self.standard_rows():
            pid = self.row_pids.get(n)
            if pid and self.row_is_card(r, pid, card):
                named.append((n, r, pid))
        if self.multi_squad():
            named = [x for x in named if x[1]["position"] == card["pos"]]
        found = []
        for n, r, pid in named:
            j = self.identity(card, pid)
            if j["ok"]:
                found.append((n, r, f"same player as Transfermarkt {pid}: {j['ev']}"))
            elif self.verbose:
                self.log(card, "-", "not the same player as", f"{r['name']} ({r['position']}): {j['ev']}")
        return self._pick_row(card, found) if found else None

    def owner_by_pid(self, card, pid):
        found = [(n, r, f"same player as Transfermarkt {pid}") for n, r in self.standard_rows()
                 if self.row_pids.get(n) == str(pid)]
        return self._pick_row(card, found) if found else None

    def owned(self, card, own, t):
        n, r, how = own
        linked = self.row_card.get(n)
        if how == "same card":
            if r["position"] == card["pos"]:
                return "skip"
            return self.relink(n, card, t, f"card #{card['id']} is now a Standard {card['pos']} card (position "
                                           f"changed in an update)", forced=True)
        try:
            rating, _prof, _semi = self.efhub_entry(card)
        except efhub.Blocked:
            raise
        except efhub.EfhubError as exc:
            self.efhub_skip(card, exc)
            return "skip"
        card["_rating"] = rating
        if round(rating, 2) <= round(float(r["rating"]), 2):
            self.log(card, "-", "skipped", f"lower-rated Standard card of {r['name']} ({r['position']} "
                     f"{float(r['rating']):.2f}{' #' + linked if linked else ''}); {how}")
            return "skip"
        return self.relink(n, card, t, f"higher-rated Standard card of the same player ({how})")

    def relink(self, n, card, t, why, forced=False):
        try:
            rating, prof, semi = self.efhub_entry(card)
        except efhub.Blocked:
            raise
        except efhub.EfhubError as exc:
            self.efhub_skip(card, exc)
            return "skip"
        card["_rating"] = rating
        card["pos"] = main_position(prof, card["pos"])
        i = self._row_index(n)
        r = self.rows[i][1]
        pid = self.row_pids[n]
        c = self.conn
        if card["pos"] != r["position"] and c.execute(
                "SELECT 1 FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
                (self.country, pid, card["pos"])).fetchone():
            self.log(card, "-", "skipped", f"{r['name']} already has a {card['pos']} row in the players file")
            return "skip"
        relink_sql = ("UPDATE game_data SET position = ?, rating = ?, proficient_positions = ?, "
                      "semiproficient_positions = ? WHERE country = ? AND player_id = ? AND position = ?",
                      (card["pos"], rating, ",".join(prof), ",".join(semi), self.country, pid, r["position"]))
        if not forced:
            c.execute("SAVEPOINT relink_probe")
            try:
                c.execute(*relink_sql)
                trial = self.simulate()
            finally:
                c.execute("ROLLBACK TO relink_probe")
                c.execute("RELEASE relink_probe")
            hurt = squad_sim.worse_slots(self.sim, trial)
            if hurt:
                self.log(card, "-", "skipped", f"keeping {r['name']}'s {r['position']} "
                         f"{float(r['rating']):.2f} card: relinking would make "
                         + "; ".join(f"{w['squad']} {w['section']} {w['slot']} worse ({w['reason']})" for w in hurt))
                return "kept"
        c.execute("BEGIN")
        c.execute(*relink_sql)
        c.execute("COMMIT")
        old_id = self.row_card.get(n)
        a = next(x for x in self.plan if x["line"] == n)
        moved_lists = a.get("new_prof") is not None
        orig = {**r, "proficient_positions": ",".join(a["old_prof"]) if moved_lists else r["proficient_positions"],
                "semiproficient_positions": ",".join(a["old_semi"]) if moved_lists else r["semiproficient_positions"]}
        a.pop("brief", None)
        for k in ("new_prof", "new_semi", "old_prof", "old_semi", "new_pos"):
            a.pop(k, None)
        a.update(action="relink", old_id=old_id, new_id=str(card["id"]), ovr=card["ovr"],
                 max=card.get("max", card["ovr"]), type=card.get("type", "Standard"), new_rating=round(rating, 2),
                 seed=True, reason=f"{why}; found while searching {t['squad']} {t['section']} {t['slot']}")
        if card["pos"] != a["pos"]:
            a["new_pos"] = card["pos"]
        a.update(positions_change(orig, {"prof": prof, "semi": semi}))
        new_row = {**r, "position": card["pos"], "rating": round(rating, 2),
                   "proficient_positions": ",".join(prof), "semiproficient_positions": ",".join(semi)}
        self.rows[i] = (n, new_row)
        self.file_by_pos[r["position"]] = [x for x in self.file_by_pos.get(r["position"], []) if x is not r]
        self.file_by_pos.setdefault(card["pos"], []).append(new_row)
        self.file_ids.add(str(card["id"]))
        self.row_card[n] = str(card["id"])
        self.relinked.append(a)
        before = self.sim
        self.sim = self.simulate()
        places = placements(self.sim, pid, card["pos"])
        self.say(f"{relink_text(a)}; lands {_where(self.sim, places)}")
        for w in squad_sim.worse_slots(before, self.sim):
            self.enqueue(make_target(w, before, f"knock-on of relinking {r['name']} #{card['id']}"))
        return "made" if verdict(t, places) == "made" else "relinked"

    def probe(self, card, rating, prof, semi):
        real, why = self.same_person(card)
        self.probe_as = f"probed as {real}: {why}" if real else ""
        pid = real or f"fill-{card['id']}"
        c = self.conn
        c.execute("SAVEPOINT probe")
        try:
            if not real:
                c.execute("INSERT OR REPLACE INTO players (player_id, name) VALUES (?, ?)", (pid, card["name"]))
                c.execute("DELETE FROM jersey WHERE player_id = ?", (pid,))
                c.execute("INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, 0, NULL, ?, ?)",
                          (pid, self.label, self.free_number()))
            self._insert_card(pid, card, rating, prof, semi)
            sim = self.simulate()
        finally:
            c.execute("ROLLBACK TO probe")
            c.execute("RELEASE probe")
        return sim, placements(sim, pid, card["pos"])

    def numbers(self, card):
        nums = standard_numbers.cached_result(self.country, card)
        if nums is None:
            nums = standard_numbers.check_cards_sync(self.country, [card])[str(card["id"])]
        if nums.get("status") not in (standard_numbers.NUMBERS, standard_numbers.NO_NUMBERS):
            self.__dict__.setdefault("unresolved", [])
            if not any(c["id"] == card["id"] for c, _w in self.unresolved):
                self.unresolved.append((dict(card), nums.get("note") or nums.get("status") or "no result"))
        return nums

    def add(self, card, rating, prof, semi, nums, outcome, t):
        card = {**card, "pos": main_position(prof, card["pos"])}
        pid = str(nums["tm_id"])
        if self.conn.execute("SELECT 1 FROM game_data WHERE country = ? AND player_id = ? AND position = ? "
                             "AND card_type != 'Standard'", (self.country, pid, card["pos"])).fetchone():
            return None
        clash = [p for p in self.conn.execute(
            "SELECT position FROM game_data WHERE country = ? AND player_id = ? AND card_type = 'Standard'",
            (self.country, pid)).fetchall() if p[0] == card["pos"] or not self.multi_squad()]
        if clash:
            mine = [p for p in self.planned if p["tm_id"] == pid and p["pos"] in {x[0] for x in clash}]
            if len(mine) != len(clash) or round(rating, 2) <= max(p["rating"] for p in mine):
                return None
            for p in mine:
                self.conn.execute("DELETE FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
                                  (self.country, pid, p["pos"]))
                self.planned.remove(p)
                self.say(f"replacing planned {p['tm_name']} ({p['pos']} {p['rating']:.2f}) #{p['card_id']} with "
                          f"higher-rated Standard card #{card['id']} ({card['pos']} {rating:.2f})")
        disk = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        try:
            prow = disk.execute("SELECT name FROM players WHERE player_id = ?", (pid,)).fetchone()
            jrows = disk.execute("SELECT idx, season, country, number FROM jersey WHERE player_id = ?",
                                 (pid,)).fetchall()
        finally:
            disk.close()
        c = self.conn
        c.execute("BEGIN")
        if prow:
            c.execute("INSERT OR REPLACE INTO players (player_id, name) VALUES (?, ?)", (pid, prow[0]))
        elif not c.execute("SELECT 1 FROM players WHERE player_id = ?", (pid,)).fetchone():
            c.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (pid, card["name"]))
        c.execute("DELETE FROM jersey WHERE player_id = ?", (pid,))
        c.executemany("INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, ?, ?, ?, ?)",
                      [(pid, *row) for row in jrows])
        self._insert_card(pid, card, rating, prof, semi)
        c.execute("COMMIT")
        tm_name = c.execute("SELECT name FROM players WHERE player_id = ?", (pid,)).fetchone()[0]
        renamed = False
        owner = self.name_owner(tm_name, card["pos"], pid)
        if owner and owner != pid:
            new, notes = pick_new_name(self.country, pid, card, card["pos"], [tm_name])
            if not new:
                c.execute("BEGIN")
                c.execute("DELETE FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
                          (self.country, pid, card["pos"]))
                c.execute("COMMIT")
                self.note(f"! unresolved {card['name']} #{card['id']}: name '{tm_name}' maps to pes.db player "
                          f"{owner}, not Transfermarkt {pid}, and no free name ({'; '.join(notes)})")
                return None
            self.note(f"name {card['name']} #{card['id']}: '{tm_name}' maps to pes.db player {owner}; "
                      f"using '{new}' (Transfermarkt {pid})")
            tm_name = new
            renamed = True
            c.execute("UPDATE players SET name = ? WHERE player_id = ?", (new, pid))
        recent = self.recent_for(pid, card, tm_name, prof, semi, nums.get("numbers") or ())
        if recent:
            c.execute("UPDATE game_data SET recent = 1 WHERE country = ? AND player_id = ? AND position = ?",
                      (self.country, pid, card["pos"]))
        before = self.sim
        self.sim = self.simulate()
        places = placements(self.sim, pid, card["pos"])
        self.planned.append({
            "name": card["name"], "tm_name": tm_name, "tm_id": pid, "pos": card["pos"],
            "rating": round(rating, 2), "recent": recent, "card_id": card["id"], "ovr": card["ovr"],
            "max": card.get("max", card["ovr"]), "type": card.get("type", "Standard"),
            "prof": prof, "semi": semi, "numbers": nums["numbers"], "outcome": outcome,
            "target": f"{t['squad']} {t['section']} {t['slot']}", "where": _where(self.sim, places),
            "db_name": tm_name if renamed else None,
        })
        self.planned_ids.add(card["id"])
        for w in squad_sim.worse_slots(before, self.sim):
            self.enqueue(make_target(w, before, f"knock-on of {card['name']} #{card['id']}"))
        return places

    def name_owner(self, name, pos, pid):
        override = fetch_game_data.get_manual_override(self.country, name, position=pos)
        if override:
            return str(override)
        key = fetch_game_data.normalize_name(name)
        rows = self.conn.execute("SELECT player_id, name FROM players").fetchall()
        others = sorted({str(p) for p, n in rows if fetch_game_data.normalize_name(n) == key} - {pid})
        return ", ".join(others) or None

    def enqueue(self, t, front=False):
        k = target_key(t)
        if k in self.seen:
            return
        self.seen.add(k)
        if front:
            self.queue.insert(0, t)
        else:
            self.queue.append(t)

    def say(self, text):
        if self.header:
            self.out(self.header)
            self.header = None
        self.out(f"  {'':<10} {text}")

    def note(self, text):
        if self.verbose:
            self.say(text)

    def log(self, card, mark, what, detail="", extra=""):
        if card.get("_rating") is not None:
            label = f"{card['pos']} {card['_rating']:.2f}"
        else:
            label = f"{card['pos']} OVR {card['ovr']}"
        text = f"{mark} {card['name']} ({label}) #{card['id']} {what}"
        if detail:
            text += f", {detail}"
        if extra and self.verbose:
            text += f"; {extra}"
        if mark == "-":
            self.note(text)
        else:
            self.say(text)

    def tiers(self, t):
        positions = target_positions(t)
        if t["section"] == "wildcard":
            return [("main", positions)]
        if t.get("compact") and t["section"] == "substitutes":
            occ = t.get("after")
            rank = squad_sim.bench_rank(occ, t["slot"]) if occ else len(TIERS) - 1
            return [(k, positions) for k in TIERS[:min(rank, len(TIERS) - 1) + 1]]
        kinds = TIERS if t["section"] == "substitutes" else TIERS[:2]
        return [(k, positions) for k in kinds]

    def tier_cards(self, kind, positions):
        if kind == "main":
            return self.cards_at(positions)
        others = [p for p in cardfetch.POSITIONS if p not in positions]
        level, what = (2, "proficient") if kind == "proficient" else (1, "semi-proficient or better")
        iters = [current_iter(self.country, cardfetch.ranked_cards(self.country, others, plays=(slot, level),
                                                                    label=f"other positions {what} at {slot}"),
                              others)
                 for slot in positions]
        return iters[0] if len(iters) == 1 else merge_by_ovr(iters)

    def known_positions(self, card):
        cid = str(card["id"])
        e = self.ratings.get((cid, card.get("pos"), card["ovr"]))
        if e is None:
            e = efhub.load_cache().get(str(int(cid)))
            if efhub._entry_due(e, card["ovr"], date.today(), card.get("pos")):
                return None
        if not (isinstance(e.get("prof"), list) and isinstance(e.get("semi"), list)):
            return None
        return list(e["prof"]), list(e["semi"])

    def run_target(self, t):
        self.header = f"  {'search':<10} {describe_target(t) if self.verbose else short_target(t)}"
        if self.verbose:
            self.out(self.header)
            self.header = None
        done = "resolved: slot already upgraded by earlier additions" if t.get("upgrade") else \
            "resolved: no longer worse after earlier additions"
        if not still_open(t, self.sim):
            self.note(done)
            return
        special = special_wildcard(t, self.sim)
        if special:
            self.note(f"skipped: the wildcard is now {_short(special)}, a {special['card_type']} card no Standard "
                      f"card can outrate")
            return
        for i, (kind, positions) in enumerate(self.tiers(t)):
            if i and not still_open(t, self.sim):
                self.note(done)
                return
            result = self.walk(t, kind, positions)
            if result == "resolved":
                return
            if result:
                self.same_whole_number(*result, t, kind, positions)
                return
        self.note("every tier walked; slot left as it is")

    def walk(self, t, kind, positions):
        slots = list(positions)
        scope = "all positions" if positions == [None] else "/".join(positions)
        slot = scope
        cands = self.tier_cards(kind, positions)
        tier = f"tier {TIER_NAMES[kind]} {scope}"
        self.note(f"{tier}: walking by OVR" + ("" if kind == "main" else
                  f" through other main positions that pesdb lists as playing {slot}"))
        skipped_in_file = []
        not_listed = 0
        looked = 0
        result = None
        for card in cands:
            looked += 1
            card = dict(card)
            if card["id"] in self.planned_ids:
                continue
            if _cached_data_only(card):
                self.efhub_skip(card, efhub.DataOnly(data_only_text(card)))
                continue
            if kind != "main":
                known = self.known_positions(card)
                if known and not in_tier(kind, slots, *known):
                    not_listed += 1
                    continue
            seen = self.__dict__.setdefault("owner_seen", {})
            if card["id"] in seen:
                skipped_in_file.append(f"{card['name']} #{card['id']} ({seen[card['id']]})")
                continue
            own = self.owner(card)
            if own:
                done = self.owned(card, own, t)
                if done == "made":
                    result = (card, card["_rating"])
                    break
                if done == "kept":
                    seen[card["id"]] = (f"{own[1]['name']} keeps the {own[1]['position']} card, which "
                                        f"serves the squad better")
                if done == "skip":
                    seen[card["id"]] = (f"card #{card['id']} already linked to {own[1]['name']} "
                                        f"({own[1]['position']})" if own[2] == "same card"
                                        else f"not the highest-rated Standard card of {own[1]['name']}")
                    if own[2] == "same card":
                        skipped_in_file.append(f"{card['name']} #{card['id']} ({seen[card['id']]})")
                if done == "relinked" and not still_open(t, self.sim):
                    self.note("resolved: no longer worse after the relink")
                    result = "resolved"
                    break
                continue
            why = self.in_file(card)
            if why:
                skipped_in_file.append(f"{card['name']} #{card['id']} ({why})")
                continue
            best = card["ovr"] + 0.99
            sim, places = self.probe(card, best, *best_case(kind, card, slots))
            best_verdict = verdict(t, places)
            if best_verdict != "made" and self.probe_as:
                self.log(card, "-", "skipped", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)}: "
                         f"{_where(sim, places)}; {self.probe_as}, the drafter keeps one card per player")
                continue
            if best_verdict == "out":
                self.log(card, "-", "pre-screen stop", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)}"
                         f" + unique number: {_where(sim, places)}", "lower OVR cannot do better")
                break
            best_where = _where(sim, places)
            try:
                rating, prof, semi = self.efhub_entry(card)
            except efhub.Blocked:
                raise
            except efhub.EfhubError as exc:
                self.efhub_skip(card, exc)
                continue
            card["_rating"] = rating
            if not in_tier(kind, slots, prof, semi):
                if self.verbose:
                    self.log(card, "-", f"skipped not {TIER_NAMES[kind]}", f"efHUB positions "
                             f"{efhub.format_positions(prof)}, {efhub.format_positions(semi)}")
                continue
            sim, places = self.probe(card, rating, prof, semi)
            if verdict(t, places) != "made":
                if best_verdict == "elsewhere":
                    self.log(card, "-", "skipped", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)} "
                             f"lands {best_where}; exact rating + unique number: {_where(sim, places)}",
                             "that slot gets its own search")
                    continue
                if not places:
                    self.log(card, "-", "skipped", "exact rating + unique number: not selected")
                    continue
                exact = _where(sim, places)
                hit = self.bonus_add(card, rating, prof, semi, exact,
                                     f"best case reaches the target; exact rating lands {exact}", t)
                if hit == "made":
                    result = (card, rating)
                    break
                if hit == "resolved":
                    self.note("resolved: no longer worse after the bonus card")
                    result = "resolved"
                    break
                continue
            nums = self.numbers(card)
            if nums.get("transient"):
                self.log(card, "!", "skipped", f"{nums['note']}; target kept pending")
                self.incomplete.append(t)
                continue
            if not nums["usable"]:
                self.log(card, "-", "skipped", _no_numbers(nums))
                continue
            own = self.owner_by_pid(card, nums["tm_id"])
            if own:
                done = self.owned(card, own, t)
                if done == "made":
                    result = (card, rating)
                    break
                continue
            places = self.add(card, rating, prof, semi, nums, "tried", t)
            if places is None:
                self.log(card, "-", "skipped", f"Transfermarkt id {nums['tm_id']} already has a Standard row "
                         f"rated the same or higher (or a {card['pos']} row) in the players file or this run")
                continue
            if landed(t, places, self.sim):
                self.planned[-1]["outcome"] = "made it"
                self.log(card, "+", "added (made it)", f"numbers {_nums(nums)}; lands {_where(self.sim, places)}")
                result = (card, rating)
                break
            if verdict(t, places) == "made":
                self.planned[-1]["outcome"] = "made it"
                self.log(card, "+", "added (made it)", f"numbers {_nums(nums)}; lands {_where(self.sim, places)}; "
                         f"{t['section']} {t['slot']} itself is still open, walk continues")
                continue
            self.log(card, "+", "added (tried)", f"numbers {_nums(nums)}; with real numbers: "
                     f"{_where(self.sim, places)}")
            if not still_open(t, self.sim):
                self.note("resolved: no longer open after this addition")
                result = "resolved"
                break
        else:
            if self.verbose:
                self.note(f"{tier}: candidates exhausted")
        if self.verbose and skipped_in_file:
            self.note(f"already in players file: {len(skipped_in_file)} (" + "; ".join(skipped_in_file) + ")")
        if self.verbose and not_listed:
            self.note(f"not listing {slot} as {TIER_NAMES[kind]} (efHUB positions already known): {not_listed}")
        if self.verbose:
            self.note(f"{tier}: looked at {looked} card(s)")
        return result

    def bonus_add(self, card, rating, prof, semi, exact, why, t):
        nums = self.numbers(card)
        if nums.get("transient"):
            self.log(card, "!", "skipped (bonus)", f"{nums['note']}; target kept pending",
                     f"exact rating lands {exact}")
            self.incomplete.append(t)
            return None
        if not nums["usable"]:
            self.log(card, "-", "skipped (bonus)", _no_numbers(nums), f"exact rating lands {exact}")
            return None
        reason = f"bonus while searching {t['squad']} {t['section']} {t['slot']}: {why}"
        places = self.add(card, rating, prof, semi, nums, "bonus", t)
        if places is None:
            self.log(card, "-", "skipped (bonus)", f"Transfermarkt id {nums['tm_id']} already has a "
                     f"{card['pos']} row in the players file")
            return None
        p = self.planned[-1]
        p["target"] = reason
        where = _where(self.sim, places)
        if verdict(t, places) == "made":
            p["outcome"] = "made it"
            self.log(card, "+", "added (made it)", f"numbers {_nums(nums)}; lands {where}", why)
            return "made" if landed(t, places, self.sim) else None
        if not places:
            p["outcome"] = "tried (bonus)"
            self.log(card, "+", "added (tried as bonus)", f"numbers {_nums(nums)}; with real numbers: "
                     f"not selected", why)
        else:
            self.log(card, "+", "added (bonus)", f"numbers {_nums(nums)}; lands {where}", why)
        if not still_open(t, self.sim):
            return "resolved"
        return None

    def same_whole_number(self, card, rating, t, kind="main", positions=None):
        level = math.floor(round(rating, 2))
        slots = list(positions or [card["pos"]])
        pool = self.cards_at(slots) if kind == "main" else self.tier_cards(kind, positions)
        for c in pool:
            c = dict(c)
            if c["ovr"] < level - 1:
                break
            if c["id"] in self.planned_ids or abs(c["ovr"] - level) > 1 or self.in_file(c) or _cached_data_only(c):
                continue
            if kind != "main":
                known = self.known_positions(c)
                if known and not in_tier(kind, slots, *known):
                    continue
            try:
                r, prof, semi = self.efhub_entry(c)
            except efhub.Blocked:
                raise
            except efhub.DataOnly as exc:
                self.efhub_skip(c, exc)
                continue
            except efhub.EfhubError as exc:
                self.log(c, "!", "skipped (same whole number)", f"efHUB error: {exc}")
                continue
            c["_rating"] = r
            if math.floor(round(r, 2)) != level or not in_tier(kind, slots, prof, semi):
                continue
            nums = self.numbers(c)
            if nums.get("transient"):
                self.log(c, "!", "skipped (same whole number)", f"{nums['note']}; target kept pending")
                self.incomplete.append(t)
                continue
            if not nums["usable"]:
                self.log(c, "-", "skipped (same whole number)", _no_numbers(nums))
                continue
            places = self.add(c, r, prof, semi, nums, "same whole number", t)
            if places is None:
                self.log(c, "-", "skipped (same whole number)", f"Transfermarkt id {nums['tm_id']} already in file")
                continue
            self.log(c, "+", "added (same whole number)", f"numbers {_nums(nums)}; lands {_where(self.sim, places)}")

    def run(self):
        pending = load_pending().get(self.country, {})
        for t in pending.get("targets", []):
            t = {k: v for k, v in t.items() if k != "dry_run"}
            t["origin"] = f"pending since {pending.get('t', '?')}"
            self.enqueue(t)
        base = self.baseline()
        worse = squad_sim.worse_slots(base, self.sim)
        resumed = len(self.queue)
        for w in worse:
            self.enqueue(make_target(w, base, "baseline"))
        before = len(self.queue)
        for t in upgrade_targets(self.sim, [t for t in self.queue if not t.get("upgrade")]):
            self.enqueue(t)
        ups = len(self.queue) - before
        if self.queue or self.verbose:
            self.out(f"  {'search':<10} {len(worse)} slot(s) worse than {self.country}.txt, {ups} upgrade target(s)"
                     + (f", {resumed} pending target(s) resumed" if pending else ""))
        stopped = None
        for round_no in range(1, MAX_ROUNDS + 1):
            planned_before = len(self.planned) + len(self.relinked)
            while self.queue:
                t = self.queue[0]
                try:
                    self.run_target(t)
                except INTERRUPTS as exc:
                    stopped = f"{type(exc).__module__}.{type(exc).__name__}: {exc}"
                    break
                self.queue.pop(0)
            if stopped or len(self.planned) + len(self.relinked) == planned_before:
                break
            for w in squad_sim.worse_slots(base, self.sim):
                self.enqueue(make_target(w, base, f"round {round_no + 1}"))
            for t in upgrade_targets(self.sim, [t for t in self.queue if not t.get("upgrade")]):
                self.enqueue(t)
            if not self.queue:
                break
            if round_no == MAX_ROUNDS:
                self.out(f"  {'search':<10} ! ERROR: no convergence after {MAX_ROUNDS} rounds; {len(self.queue)} "
                         f"slot(s) were still changing, so another run may add or move rows")
                self.not_converged = True
                break
            self.out(f"  {'search':<10} round {round_no + 1}: {len(self.queue)} slot(s) changed by earlier additions")
        left = self.queue + [t for t in self.incomplete if t not in self.queue]
        self.update_pending(left, pending)
        if stopped:
            self.out(f"  {'search':<10} ! stopped: {stopped}; {len(left)} target(s) saved to standard_pending")
        return {"worse": worse, "planned": self.planned, "stopped": stopped, "pending": left,
                "not_converged": getattr(self, "not_converged", False),
                "unresolved": self.unresolved, "relinked": self.relinked}

    def update_pending(self, left, previous):
        data = load_pending()
        kept = [] if not self.dry_run else [t for t in previous.get("targets", []) if not t.get("dry_run")]
        if left:
            keys = {target_key(t) for t in kept}
            kept += [{**t, "dry_run": self.dry_run} for t in left if target_key(t) not in keys]
        if kept:
            data[self.country] = {"t": date.today().isoformat(), "targets": kept}
        elif self.country in data:
            del data[self.country]
        else:
            return
        save_pending(data)


SUMMARY_WIDTH = 220


def _brief_reason(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= SUMMARY_WIDTH else text[:SUMMARY_WIDTH - 3] + "..."


def unresolved_lines(country, plan, cards):
    items = [f"row {a['name']} ({a['pos']} {a['rating']:.2f}): {_brief_reason(a.get('reason'))}" for a in plan if a["action"] == "unresolved"]
    items += [f"card {c['name']} ({c['pos']} OVR {c['ovr']}) #{c['id']}: {_brief_reason(why)}" for c, why in cards]
    if not items:
        return [f"  {'unresolved':<10} none for {country}"]
    return [f"  {'unresolved':<10} {len(items)} not resolved for {country}:"] + [f"  {'':<10} - {i}" for i in items]


def format_planned(p):
    nums = "/".join(str(n) for n in p["numbers"])
    return [f"  {'planned':<10} + {row_text(p)} ({p['outcome']})",
            f"  {'':<10}   card #{p['card_id']} TM {p['tm_id']} '{p['tm_name']}' numbers {nums}; "
            f"for {p['target']}; lands {p['where']}"]


RERATED = ("rating", "relink", "link")


class WriteFailed(Exception):
    pass


def _read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _atomic_bytes(path, data, sort=False):
    path = str(path)
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if sort:
            sort_players.sort_file(tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _restore(path, data):
    if data is None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    else:
        _atomic_bytes(path, data)


def _json_bytes(data, newline):
    return (json.dumps(data, ensure_ascii=False, indent=1) + ("\n" if newline else "")).encode("utf-8")


def row_text(p):
    return (f"{p['tm_name']}, {p['pos']}, {p['rating']:.2f}, {p['recent']}, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}")


def _set_rating(line, rating):
    parts = line.split(",")
    lead = parts[2][: len(parts[2]) - len(parts[2].lstrip())]
    parts[2] = f"{lead}{rating:.2f}"
    return ",".join(parts)


def _set_position(line, pos):
    parts = line.split(",")
    lead = parts[1][: len(parts[1]) - len(parts[1].lstrip())]
    parts[1] = f"{lead}{pos}"
    return ",".join(parts)


def _set_positions(line, prof, semi):
    spans = [m.span() for m in re.finditer(r"\[[^\]]*\]", line)]
    if len(spans) != 2:
        raise WriteFailed(f"expected two bracketed position lists: {line.strip()}")
    (a, b), (c, d) = spans
    fmt = efhub.format_positions
    return line[:a] + fmt(prof) + line[b:c] + fmt(semi) + line[d:]


def players_content(path, plan, added):
    by_line = {a["line"]: a for a in plan}
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    out, counts = [], {"removed": 0, "updated": 0, "relinked": 0, "positions": 0, "renamed": 0, "moved": 0}
    for n, line in enumerate(lines, start=1):
        a = by_line.get(n)
        if a and (a["action"] in RERATED + ("remove",) or a.get("new_prof") is not None or a.get("rename")):
            ok, data = parse_line(line.strip(), n)
            if not ok or data["card_type"] != "Standard" or data["name"] != a["name"] \
                    or data["position"] != a["pos"]:
                raise WriteFailed(f"line {n} changed since it was planned: {line.strip()}")
            if a["action"] == "remove":
                counts["removed"] += 1
                continue
            if a.get("new_rating") is not None and round(data["rating"], 2) != a["new_rating"]:
                line = _set_rating(line, a["new_rating"])
                counts["updated"] += 1
            if a.get("new_prof") is not None and (
                    set(_split(data["proficient_positions"])) != set(a["new_prof"])
                    or set(_split(data["semiproficient_positions"])) != set(a["new_semi"])):
                line = _set_positions(line, a["new_prof"], a["new_semi"])
                counts["positions"] += 1
            if a["action"] == "relink":
                counts["relinked"] += 1
            if a.get("new_pos") and a["new_pos"] != data["position"]:
                line = _set_position(line, a["new_pos"])
                counts["moved"] += 1
            if a.get("rename"):
                lead = line[: len(line) - len(line.lstrip())]
                line = lead + a["rename"]["to"] + line.lstrip()[len(a["name"]):]
                counts["renamed"] += 1
        out.append(line)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    out += [row_text(p) + "\n" for p in added]
    return "".join(out), counts


def check_added(country, added):
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        name_map, ambiguous = load_player_id_map(conn)
        ok, skipped = [], []
        for p in added:
            data = {"name": p["tm_name"], "position": p["pos"]}
            try:
                pid = resolve_row_id(conn, country, data, name_map, ambiguous, 0)
            except ValueError as exc:
                skipped.append((p, str(exc)))
                continue
            if str(pid) != str(p["tm_id"]):
                skipped.append((p, f"'{p['tm_name']}' resolves to player_id {pid}, not Transfermarkt id "
                                   f"{p['tm_id']}; add an alias or override"))
                continue
            ok.append(p)
    finally:
        conn.close()
    return ok, skipped


def needs_alias(file_name, pesdb_name):
    return cardfetch.name_score(file_name, pesdb_name) == 0 and cardfetch.loose_score(file_name, pesdb_name) != 3


def update_card_names(country, added, raw, plan=()):
    data = json.loads(raw) if raw else {}
    nation = data.setdefault(country, {})
    known = {_norm(k): k for k in nation}
    added_names, notes = [], []
    for a in plan:
        r = a.get("rename")
        if not r:
            continue
        old = known.get(_norm(a["name"]))
        if old and _norm(nation[old]) == _norm(r["card_name"]):
            del nation[old]
            del known[_norm(a["name"])]
            added_names.append(f"removed {old} -> {r['card_name']}")
        added = list(added) + [{"tm_name": r["to"], "card_name": r["card_name"], "name": r["card_name"]}]
    for p in added:
        pesdb_name = p.get("card_name") or p["name"]
        if not needs_alias(p["tm_name"], pesdb_name):
            continue
        k = known.get(_norm(p["tm_name"]))
        if k is None:
            nation[p["tm_name"]] = pesdb_name
            known[_norm(p["tm_name"])] = p["tm_name"]
            added_names.append(f"{p['tm_name']} -> {pesdb_name}")
        elif _norm(nation[k]) != _norm(pesdb_name):
            notes.append(f"card_names.json already maps {k} -> {nation[k]}, not {pesdb_name}; left as is")
    if not nation:
        del data[country]
    return data, added_names, notes


def update_card_cache(country, plan, added, raw, today):
    data = json.loads(raw) if raw else {}
    cards, miss = data.get("cards", {}), data.get("miss", {})
    stats = {"seeded": 0, "kept": 0, "rekeyed": 0, "rerated": 0, "dropped": 0}
    seeded = []

    def seed(key, card_id, ctype, ovr, mx, rating):
        rated = f"{rating:.2f}"
        miss.pop(key, None)
        old = cards.get(key)
        if old and str(old.get("id")) == str(card_id) and old.get("rating") == rated \
                and old.get("status") == "confirmed":
            stats["kept"] += 1
            seeded.append((key, old, "already seeded"))
            return
        cards[key] = {"id": str(card_id), "type": ctype, "ovr": ovr, "max": mx, "rating": rated,
                      "status": "confirmed", "t": today}
        stats["seeded"] += 1
        seeded.append((key, cards[key], "seeded"))

    for a in plan:
        old_key = card_key(country, a["name"], a["pos"], "Standard", a["rating"])
        if a["action"] == "remove":
            hit = cards.pop(old_key, None)
            gone = miss.pop(old_key, None)
            stats["dropped"] += int(hit is not None or gone is not None)
            continue
        if a.get("rename") and a.get("new_rating") is None:
            a = {**a, "new_rating": a["rating"]}
        if (a["action"] not in RERATED and not a.get("rename")) or a.get("new_rating") is None:
            continue
        name = a["rename"]["to"] if a.get("rename") else a["name"]
        new_key = card_key(country, name, a.get("new_pos") or a["pos"], "Standard", a["new_rating"])
        if new_key != old_key:
            moved = cards.pop(old_key, None)
            miss.pop(old_key, None)
            if moved is not None:
                cards[new_key] = moved
                stats["rekeyed"] += 1
        if a["action"] == "relink" or a.get("seed") or a.get("rename"):
            seed(new_key, a["new_id"], a.get("type", "Standard"), a["ovr"], a.get("max", a["ovr"]),
                 a["new_rating"])
            continue
        entry = cards.get(new_key)
        rated = f"{a['new_rating']:.2f}"
        if entry is not None and entry.get("rating") != rated:
            entry["rating"] = rated
            entry["ovr"], entry["max"] = a["ovr"], a.get("max", entry.get("max"))
            stats["rerated"] += 1
    for p in added:
        seed(card_key(country, p["tm_name"], p["pos"], "Standard", p["rating"]), p["card_id"],
             p.get("type", "Standard"), p["ovr"], p.get("max", p["ovr"]), p["rating"])
    out = {"cards": dict(sorted(cards.items())), "miss": dict(sorted(miss.items()))}
    return out, stats, seeded


def reload_nation(country):
    old_argv = sys.argv[:]
    try:
        sys.argv[:] = [str(ROOT / "scripts" / "fetch_game_data.py"), country]
        fetch_game_data.main()
    finally:
        sys.argv[:] = old_argv


def write_changes(country, plan, planned, pending_before, out=print, verbose=False):
    with runlock.section(f"write_changes {country}"):
        return _write_changes(country, plan, planned, pending_before, out, verbose)


def _write_changes(country, plan, planned, pending_before, out=print, verbose=False):
    players_path = resolve_players_file(country)
    for p in planned:
        if p.get("db_name"):
            set_player_name(p["tm_id"], p["db_name"])
    added, skipped = check_added(country, planned)
    for p, why in skipped:
        out(f"  {'write':<10} - skipped {row_text(p)} (card #{p['card_id']}): {why}")
    changes = [a for a in plan if a["action"] == "remove" or a.get("new_prof") is not None or a.get("rename")
               or (a["action"] in RERATED and a.get("new_rating") is not None
                   and (a["new_rating"] != a["rating"] or a["action"] == "relink" or a.get("seed")))]
    if not changes and not added:
        out(f"  {'write':<10} nothing to write")
        return 0
    originals = {path: _read_bytes(path) for path in (players_path, CARD_CACHE_PATH, CARD_NAMES_PATH)}
    content, counts = players_content(players_path, plan, added)
    cache, stats, seeded = update_card_cache(country, plan, added, originals[CARD_CACHE_PATH],
                                             date.today().isoformat())
    names, alias_added, notes = update_card_names(country, added, originals[CARD_NAMES_PATH], plan)
    for note in notes:
        out(f"  {'names':<10} {note}")
    names_newline = originals[CARD_NAMES_PATH] is None or originals[CARD_NAMES_PATH].endswith(b"\n")
    cache_newline = bool(originals[CARD_CACHE_PATH]) and originals[CARD_CACHE_PATH].endswith(b"\n")
    try:
        _atomic_bytes(players_path, content.encode("utf-8"), sort=True)
        _atomic_bytes(CARD_CACHE_PATH, _json_bytes(cache, cache_newline))
        if alias_added:
            _atomic_bytes(CARD_NAMES_PATH, _json_bytes(names, names_newline))
        reload_nation(country)
    except BaseException as exc:
        for path, data in originals.items():
            _restore(path, data)
        save_pending(pending_before)
        reason = f"exit {exc.code}" if isinstance(exc, SystemExit) else f"{type(exc).__name__}: {exc}"
        out(f"  {'write':<10} ! failed ({reason}); restored {os.path.basename(players_path)}, "
            f"{CARD_CACHE_PATH.name}, {CARD_NAMES_PATH.name} and standard_pending")
        return 1
    if verbose:
        for key, entry, how in seeded:
            out(f"  {'cache':<10} {how} {key} #{entry['id']} {entry['rating']}")
    for a in alias_added:
        out(f"  {'names':<10} added {a}")
    out(f"  {'write':<10} {os.path.basename(players_path)}: +{len(added)} added, -{counts['removed']} removed, "
        f"{counts['updated']} rating(s) updated, {counts['positions']} position list(s) updated, "
        f"{counts['relinked']} relinked, {counts['moved']} position(s) moved, {counts['renamed']} renamed")
    out(f"  {'':<10} {CARD_CACHE_PATH.name}: {stats['seeded']} seeded, {stats['kept']} already seeded, "
        f"{stats['rekeyed']} re-keyed, {stats['rerated']} rating field(s) updated, {stats['dropped']} dropped; "
        f"{CARD_NAMES_PATH.name}: {len(alias_added)} added")
    return 0


ESPN_TIERS = (
    ("exact name", lambda want, got: cardfetch.name_score(want, got) == 3),
    ("name tokens", lambda want, got: _full_tokens_match(want, got)),
    ("loose name", lambda want, got: cardfetch.loose_score(want, got) == 3),
    ("phonetic name", lambda want, got: cardfetch.name_score(want, got) == 1),
)


def _full_tokens_match(want, got):
    a, b = cardfetch.norm(want).split(), cardfetch.norm(got).split()
    if not a or not b or any(len(t) == 1 for t in a + b):
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return cardfetch._tokens_match(short, long)


def espn_match_names(aliases):
    clean = [a for a in sorted(aliases) if cardfetch.norm(a) and all(len(t) > 1 for t in cardfetch.norm(a).split())]
    multi = [a for a in clean if len(cardfetch.norm(a).split()) > 1]
    return multi or clean or sorted(aliases)


def _surname(name):
    tokens = cardfetch.norm(name).split()
    return tokens[-1] if tokens else ""


def espn_search_terms(names):
    ordered = sorted(names, key=lambda n: (-len(n.split()), n))
    terms = ordered + [_surname(n) for n in ordered if len(_surname(n)) >= 4]
    return list(dict.fromkeys(terms))


def _espn_hits(cards, names):
    people = {}
    for c in cards:
        if c["type"] == "Standard":
            group = people.setdefault(cardfetch.base_id(c["id"]), {})
            group.setdefault(c["id"], c)
    for how, test in ESPN_TIERS:
        hits = {b: list(cs.values()) for b, cs in people.items()
                if any(test(n, c["name"]) for n in names for c in cs.values())}
        if hits:
            return how, hits
    return None, {}


def _espn_weak(cards, names):
    return sorted({f"{c['name']} #{c['id']} {c['pos']}" for c in cards if c["type"] == "Standard"
                   and any(cardfetch.loose_score(_surname(n), c["name"]) >= 1 for n in names)})


def _card_roles(card, entry=None):
    roles = {local_position_role(card["pos"])}
    if entry:
        roles |= {local_position_role(p) for p in entry["prof"] + entry["semi"]}
    return roles - {None}


def show_fetch(site, text):
    print(f"  {site:<10} {text}", flush=True)


def data_only_text(card):
    return (f"data-only card #{card['id']} '{card['name']}': no club, no GP price, level cap 1 (a licence-free "
            f"name; the game does not offer it for selection)")


def _efhub_entry(card):
    before = len(efhub.REQUEST_LOG)
    entry = efhub.cached_entry(card["id"], ovr=card["ovr"], need_positions=True, pos=card.get("pos"),
                               need_status=True)
    if len(efhub.REQUEST_LOG) > before:
        show_fetch("efhub", f"{card['name']} ({card['pos']}) #{card['id']} {float(entry['rating']):.2f}")
    if efhub.data_only(entry):
        if standard_numbers.load_entry(card["id"]):
            cachedb.standard_tm_delete([str(card["id"])])
        raise efhub.DataOnly(data_only_text(card))
    return entry


def _cached_data_only(card):
    return efhub.data_only(efhub.load_cache().get(str(int(card["id"]))))


def espn_lookup(country, espn_player, existing_names, nation_cards):
    names = espn_match_names(espn_player["aliases"])
    role = espn_player.get("role")
    base = {"espn": names[0], "role": role, "jersey": espn_player.get("jersey"), "names": names}
    for row_name in existing_names:
        if any(test(n, row_name) for n in names for _how, test in ESPN_TIERS[:3]):
            return {**base, "outcome": "existing",
                    "reason": f"name matches existing row '{row_name}' (ESPN match failed; check aliases or role)"}
    sources = [("nation Standard list", lambda: current_cards(country, nation_cards))]
    sources += [(f"name search '{t}'",
                 lambda t=t: current_cards(country, cardfetch.cached_search(t, None, "standard")[0]))
                for t in espn_search_terms(names)]
    weak, searched = [], []
    def selectable(cards):
        out = []
        for c in cards:
            try:
                if not _cached_data_only(c) and not efhub.data_only(
                        efhub.cached_entry(c["id"], ovr=c["ovr"], pos=c.get("pos"), need_status=True)):
                    out.append(c)
            except efhub.Blocked:
                raise
            except efhub.EfhubError:
                out.append(c)
        return out

    for where, load in sources:
        cards = load()
        searched.append(where)
        how, hits = _espn_hits(cards, names)
        if hits:
            hits = {b: cs for b, cs in ((b, selectable(cs)) for b, cs in hits.items()) if cs}
        if not hits:
            weak += _espn_weak(cards, names)
            continue
        fits = {b: cs for b, cs in hits.items() if not role or any(role in _card_roles(c) for c in cs)}
        if not fits and role:
            fits = {b: cs for b, cs in hits.items() if any(role in _card_roles(c, _efhub_entry(c)) for c in cs)}
        label = ", ".join(sorted(f"{c['name']} #{c['id']} {c['pos']}" for cs in hits.values() for c in cs))
        if not fits:
            return {**base, "outcome": "role", "reason": f"{where}, {how}: {label}; card positions do not fit "
                                                          f"ESPN role {role}"}
        if len(fits) > 1 or len(next(iter(fits.values()))) > 1:
            label = ", ".join(sorted(f"{c['name']} #{c['id']} {c['pos']}" for cs in fits.values() for c in cs))
            return {**base, "outcome": "ambiguous", "reason": f"{where}, {how}: {label}"}
        card = next(iter(fits.values()))[0]
        entry = _efhub_entry(card)
        if role and role not in _card_roles(card, entry):
            return {**base, "outcome": "role", "reason": f"{where}, {how}: {label}; card positions do not fit "
                                                          f"ESPN role {role}"}
        return {**base, "outcome": "add", "card": card, "rating": round(float(entry["rating"]), 2),
                "prof": list(entry["prof"]), "semi": list(entry["semi"]), "how": how, "where": where}
    if weak:
        return {**base, "outcome": "ambiguous",
                "reason": "no confident name match; possible: " + "; ".join(dict.fromkeys(weak))
                          + " (add an alias to confirm)"}
    return {**base, "outcome": "none", "reason": "no Standard card on pesdb (" + ", ".join(searched) + ")"}


def espn_row(p):
    return (f"{p['name']}, {p['pos']}, {p['rating']:.2f}, True, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}")


def seed_espn_caches(country, added, out=print):
    if not added:
        return
    with runlock.section(f"seed_espn_caches {country}"):
        _seed_espn_caches(country, added, out)


def _seed_espn_caches(country, added, out=print):
    raw_cache, raw_names = _read_bytes(CARD_CACHE_PATH), _read_bytes(CARD_NAMES_PATH)
    cache, stats, seeded = update_card_cache(country, [], added, raw_cache, date.today().isoformat())
    names, alias_added, notes = update_card_names(country, added, raw_names)
    _atomic_bytes(CARD_CACHE_PATH, _json_bytes(cache, bool(raw_cache) and raw_cache.endswith(b"\n")))
    if alias_added:
        _atomic_bytes(CARD_NAMES_PATH, _json_bytes(names, raw_names is None or raw_names.endswith(b"\n")))
    for key, entry, how in seeded:
        out(f"  {'cache':<10} {how} {key} #{entry['id']} {entry['rating']}")
    for a in alias_added:
        out(f"  {'names':<10} added {a}")
    for note in notes:
        out(f"  {'names':<10} {note}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sync and auto-fill Standard rows.")
    parser.add_argument("country")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    cardfetch.PROGRESS = show_fetch
    efhub.PROGRESS = show_fetch
    standard_numbers.PROGRESS = show_fetch
    country = os.path.basename(os.path.normpath(args.country.strip()))
    stats = standard_numbers.STATS
    pesdb0, efhub0 = len(cardfetch.REQUEST_LOG), len(efhub.REQUEST_LOG)
    tm_keys = ("tm_id_searches", "tm_quick_searches", "tm_club_fetches", "tm_scrapes", "tm_history_fetches",
               "tm_club_searches", "tm_squad_pages", "tm_roster_pages", "tm_api", "espn_searches")
    tm0 = {k: stats[k] for k in tm_keys}
    plan = sync_existing(country, dry_run=args.dry_run, out=print, verbose=args.verbose)
    try:
        prepare_renames(country, plan)
    except standard_numbers.Blocked as exc:
        print(f"  {'standard':<10} ! Transfermarkt stopped ({exc}); renames left out")
        for a in plan:
            if a.pop("rename", None):
                a.update(action="unresolved", reason=f"rename not prepared: {exc}")
    for note in standard_numbers.LEARNED:
        print(f"  {'clubs':<10} {note}")
    counts = ", ".join(f"{sum(a['action'] == k for a in plan)} {k}" for k in ACTIONS)
    counts += f", {sum(a.get('new_prof') is not None for a in plan)} positions"
    verb = "would sync" if args.dry_run else "syncing"
    print(f"  {'standard':<10} {verb} {len(plan)} Standard row(s): {counts}")
    pending_before = load_pending()
    learned0 = len(standard_numbers.LEARNED)
    result = Search(country, plan, dry_run=args.dry_run, verbose=args.verbose).run()
    if args.verbose:
        for p in result["planned"]:
            print("\n".join(format_planned(p)))
    for a in result.get("relinked", []):
        print(f"  {'planned':<10} ~ {relink_text(a)}")
    for note in standard_numbers.LEARNED[learned0:]:
        print(f"  {'clubs':<10} {note}")
    print(f"  {'search':<10} {len(result['worse'])} worse slot(s), {len(result['planned'])} planned row(s), "
          f"{len(result['pending'])} target(s) pending")
    for line in unresolved_lines(country, plan, result.get("unresolved", [])):
        print(line)
    pesdb, efh = len(cardfetch.REQUEST_LOG) - pesdb0, len(efhub.REQUEST_LOG) - efhub0
    tm = {k: stats[k] - tm0[k] for k in tm_keys}
    if args.verbose or pesdb + efh + sum(tm.values()):
        tm_total = sum(tm.values()) - tm["espn_searches"] - tm["tm_api"]
        print(f"  {'requests':<10} pesdb {pesdb}, efHUB {efh}, Transfermarkt {tm_total} "
              f"({tm['tm_id_searches']} id web searches, {tm['tm_quick_searches']} quick searches, "
              f"{tm['tm_club_fetches']} club pages, {tm['tm_scrapes']} scrapes, "
              f"{tm['tm_history_fetches']} transfer-history requests, {tm['tm_club_searches']} club searches, "
              f"{tm['tm_squad_pages']} squad pages, {tm['tm_roster_pages']} national squad pages; plus "
              f"{tm['tm_api']} JSON API calls), ESPN searches {tm['espn_searches']}")
    if args.dry_run:
        return plan, result
    code = write_changes(country, plan, result["planned"], pending_before, verbose=args.verbose)
    if code:
        raise SystemExit(code)
    if result.get("not_converged"):
        print(f"  {'search':<10} ! ERROR: {country} did not converge within {MAX_ROUNDS} rounds; "
              f"changes were written, rerun to settle it", file=sys.stderr, flush=True)
        raise SystemExit(3)
    return plan, result


if __name__ == "__main__":
    runlock.hold()
    main()
