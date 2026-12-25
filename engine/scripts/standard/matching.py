import sqlite3

import cardfetch
import clubs
import fetch_game_data
import standard_numbers
from common.paths import DB_PATH
from fetch_game_data import load_player_id_map, resolve_row_id
from jersey_fetch.names import normalize_name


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


def identity_gate(country, row, card, names=()):
    pid, tm = row_club(country, row)
    if not pid:
        return "unresolved", "row has no Transfermarkt id in pes.db; identity not checked"
    j = standard_numbers.judge(card, known_club(card) or "", pid, tm)
    ev = f"{j['ev']} (TM {pid})"
    if _refused(j, _same_name(card, row, names)):
        return "conflict", ev
    return ("ok" if j["ok"] else "unresolved"), ev


def _same_name(card, row, names):
    return normalize_name(card["name"]) in {normalize_name(n) for n in (row["name"], *names) if n}


def _refused(j, same_name=False):
    return j["ok"] is False or j["age"] is False or (bool(j["tie"]) and not same_name)


def identity_refused(country, row, cards, names=()):
    pid, tm = row_club(country, row)
    if not pid:
        return []
    out = []
    for c in cards:
        j = standard_numbers.judge(c, known_club(c) or "", pid, tm, record=False)
        if _refused(j, _same_name(c, row, names)):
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
    key = normalize_name(name)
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
        if normalize_name(n) in {normalize_name(x) for x in avoid}:
            notes.append(f"'{n}' is the clashing name")
            continue
        owner = name_owner(country, n, pos)
        if owner and str(owner) != str(tm_pid):
            notes.append(f"'{n}' maps to pes.db player {owner}")
            continue
        return n, notes
    return None, notes or [f"no Transfermarkt name for {tm_pid}"]
