import html
import json
import os
import re
from collections import Counter, defaultdict
from datetime import date

import card_release
import cardfetch
import clubs
import efhub
import tmfetch
from common.files import read_optional_json, write_atomic
from common.nations import groups

CACHE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "site_clubs.json")
CLUB_LIMIT = int(os.environ.get("EFOOTBALL_SITE_CLUB_LIMIT") or "1500")
LEAGUE_TTL_DAYS = 30
CLUB_TTL_DAYS = int(os.environ.get("EFOOTBALL_SITE_CLUB_TTL_DAYS") or "14")
CARD_LIMIT = int(os.environ.get("EFOOTBALL_SITE_CARD_LIMIT") or "20")
CARD_PAGE = "https://pesdb.net/efootball/players/card-{id}"
CARD_TEAM_RE = re.compile(r'"id":"(\d+)"[^{}]*?"team":"([^"]*)"')
CARD_NATION_RE = re.compile(r'"id":"(\d+)"[^{}]*?"countryId":(\d+)')
PACK_RE = re.compile(r"<title>[^<]* - [^()<]+ \(([^<]+)\) \| pesdb")
PACK_DAY_RE = re.compile(r"\b(\d{1,2}) ([A-Z][a-z]{2})[a-z]* '(\d\d)\b")
PACK_SEASON_RE = re.compile(r"(?<!\d)(?:\d\d)?(\d\d)[-/](?:\d\d)?(\d\d)(?!\d)")
PACK_YEAR_RE = re.compile(r"\b(19\d\d|20\d\d)\b")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
OTHER_CLUB_TYPES = {"Epic", "BigTime", "Showtime"}
RESERVE_TEAM_RE = re.compile(r"\bU\d\d\b")


def load(path=CACHE_PATH):
    data = read_optional_json(path)
    return {k: data.get(k) or {} for k in ("clubs", "players", "cards", "nations", "released", "past", "leagues")}


def by_id(items):
    return dict(sorted(items.items(), key=lambda kv: int(kv[0])))


def save(cache, path=CACHE_PATH):
    used = {club for club, _ in cache["players"].values() if club} | {club for _, club in cache["past"].values() if club}
    used |= set(cache["released"].values())
    data = {
        "clubs": {k: v for k, v in by_id(cache["clubs"]).items() if k in used},
        "players": by_id(cache["players"]),
        "cards": by_id(cache["cards"]),
        "nations": by_id(cache["nations"]),
        "released": by_id(cache["released"]),
        "past": by_id(cache["past"]),
        "leagues": by_id(cache.get("leagues", {})),
    }
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=0, separators=(",", ":")) + "\n")


def current_club(player):
    for item in player.get("clubAssignments") or []:
        if item.get("type") == "current" and item.get("clubId"):
            return str(item["clubId"])
    return ""


def due(pids, players, today, limit=CLUB_LIMIT):
    def age(pid):
        return (today - date.fromisoformat(players[pid][1])).days

    missing = [pid for pid in pids if pid not in players]
    stale = sorted((pid for pid in pids if pid in players and age(pid) >= CLUB_TTL_DAYS),
                   key=lambda pid: players[pid][1])
    return (missing + stale)[:limit]


def refresh(pids, today, log, limit=CLUB_LIMIT, path=CACHE_PATH):
    cache = load(path)
    queue = due(list(dict.fromkeys(str(pid) for pid in pids if pid)), cache["players"], today, limit)
    if not queue:
        log("Clubs: nothing to look up.")
        return cache
    log(f"Clubs: looking up {len(queue)} player(s).")
    done = 0
    try:
        for batch in tmfetch.batches(queue):
            found = tmfetch.api_by_id("players", batch)
            current = {pid: current_club(found[pid]) if pid in found else "" for pid in batch}
            new = sorted({c for c in current.values() if c and c not in cache["clubs"]}, key=int)
            named = tmfetch.api_by_id("clubs", new) if new else {}
            cache["clubs"].update({k: v.get("name") or "" for k, v in named.items()})
            for pid, club in current.items():
                if club and club not in cache["clubs"]:
                    continue
                cache["players"][pid] = [club, today.isoformat()]
                done += 1
    except tmfetch.Blocked as e:
        log(f"Clubs: Transfermarkt did not answer ({e}). Keeping the saved clubs.")
    if done:
        save(cache, path)
    log(f"Clubs: {done} player(s) updated.")
    return cache



def club_leagues(club_ids, cache, today, log, path=CACHE_PATH):
    leagues = cache.setdefault("leagues", {})
    ids = sorted((club for club in club_ids if club.isascii() and club.isdigit()), key=int)
    queue = [club for club in ids if club not in leagues
             or (today - date.fromisoformat(leagues[club][2])).days >= LEAGUE_TTL_DAYS]
    found = {}
    try:
        for batch in tmfetch.batches(queue):
            for club, row in tmfetch.api_by_id("clubs", batch).items():
                base = row.get("baseDetails") or {}
                found[club] = "" if base.get("isNationalTeam") else base.get("primaryCompetitionId") or ""
    except tmfetch.Blocked as e:
        log(f"Club leagues: Transfermarkt did not answer ({e}). Keeping saved leagues.")

    names = {code: name for code, name, _ in leagues.values() if code and name}
    codes = sorted(set(found.values()) - {""})
    try:
        for batch in tmfetch.batches(codes):
            names.update({code: row["name"] for code, row in tmfetch.api_by_id("competitions", batch).items()
                          if row.get("name")})
    except tmfetch.Blocked as e:
        log(f"League names: Transfermarkt did not answer ({e}). Keeping saved names.")

    updated = {club: [code, names.get(code, ""), today.isoformat()]
               for club, code in found.items() if not code or code in names}
    if updated:
        leagues.update(updated)
        save(cache, path)
        log(f"Club leagues: {len(updated)} club(s) updated.")
    return {club: leagues[club][:2] for club in ids if club in leagues and leagues[club][0]}


def _known(cache, club):
    return club if club and not clubs.is_unknown(cache["clubs"].get(club)) else None


def club_of(cache, pid):
    return _known(cache, (cache["players"].get(str(pid)) or ("",))[0])


def parse_card_teams(page):
    return {card: efhub.club_name(team) for card, team in CARD_TEAM_RE.findall(efhub.flight(page))}


def nations_by_id(log):
    try:
        return {str(cardfetch.nation_id(nation)[0]): nation for nation in groups()}
    except cardfetch.Unavailable as e:
        log(f"Card nations: pesdb did not answer ({e}). They are tried on the next build.")
        return {}


def cards_to_check(cards, current, standard):
    special = [(card, kind) for card, kind in cards if card and card not in standard]
    if current and not any(kind in OTHER_CLUB_TYPES for _, kind in special):
        return []
    return [card for card, _ in special]


def refresh_cards(players, log, cache, limit=CARD_LIMIT, path=CACHE_PATH, need_nation=frozenset()):
    queue = [[c for c in ids if c not in cache["cards"] or c in need_nation and c not in cache["nations"]]
             for ids in players]
    queue = [ids for ids in queue if ids][:limit]
    if not queue:
        log("Card clubs: nothing to look up.")
        return cache
    log(f"Card clubs: looking up {len(queue)} player(s) on efHUB.")
    by_id = nations_by_id(log) if any(c in need_nation for ids in queue for c in ids) else {}
    done = 0
    for n, ids in enumerate(queue, 1):
        try:
            page = efhub._fetch(efhub.PLAYER_URL.format(id=ids[0]))
            teams, countries = parse_card_teams(page), dict(CARD_NATION_RE.findall(efhub.flight(page)))
        except efhub.Blocked as e:
            log(f"Card clubs: efHUB did not answer ({e}). The rest are tried on the next build.")
            break
        except efhub.EfhubError as e:
            log(f"  fail card #{ids[0]}: {e}")
            continue
        if ids[0] not in teams:
            log(f"  fail card #{ids[0]}: not found on its own page")
            continue
        cache["cards"].update({c: teams[c] for c in ids if c in teams})
        cache["nations"].update({c: by_id[countries[c]] for c in ids if c in need_nation and countries.get(c) in by_id})
        done += 1
        if n % 25 == 0:
            save(cache, path)
            log(f"  {n}/{len(queue)} players")
    if done:
        save(cache, path)
    log(f"Card clubs: {done} player(s) updated.")
    return cache


def parse_pack(page):
    m = PACK_RE.search(page)
    return html.unescape(m[1]).strip() if m else ""


def pack_date(pack, today):
    def full(yy):
        return 2000 + int(yy) if int(yy) <= today.year % 100 + 1 else 1900 + int(yy)

    day = PACK_DAY_RE.search(pack)
    if day and day[2] in MONTHS:
        return date(full(day[3]), MONTHS.index(day[2]) + 1, int(day[1]))
    season = PACK_SEASON_RE.search(pack)
    if season and (int(season[1]) + 1) % 100 == int(season[2]):
        return date(full(season[2]), 1, 1)
    year = PACK_YEAR_RE.search(pack)
    return date(int(year[1]), 6, 15) if year else None


def club_at(history, day):
    moves = []
    for item in ((history or {}).get("history") or {}).get("terminated") or []:
        moved = str((item.get("details") or {}).get("date") or "")[:10]
        if moved:
            moves.append((moved, str((item.get("transferSource") or {}).get("clubId") or ""),
                          str((item.get("transferDestination") or {}).get("clubId") or "")))
    moves.sort()
    before = [move for move in moves if move[0] <= day.isoformat()]
    return before[-1][2] if before else moves[0][1] if moves else ""


def refresh_past(wanted, today, log, cache, limit=CARD_LIMIT, path=CACHE_PATH):
    queue = [(card, pid) for card, pid in wanted if card not in cache["past"]][:limit]
    if not queue:
        log("Past clubs: nothing to look up.")
        return cache
    log(f"Past clubs: looking up {len(queue)} card(s).")
    histories, done = {}, 0
    try:
        for card, pid in queue:
            cardfetch._pace(cardfetch.LIST_MIN_INTERVAL)
            pack = parse_pack(cardfetch._fetch(CARD_PAGE.format(id=card)))
            day, club = pack_date(pack, today), ""
            if day:
                if pid not in histories:
                    histories[pid] = tmfetch.api_json(f"/transfer/history/player/{pid}")
                club = club_at(histories[pid], day)
            if club and club not in cache["clubs"]:
                cache["clubs"].update({k: v.get("name") or "" for k, v in tmfetch.api_by_id("clubs", [club]).items()})
            cache["past"][card] = [pack, club if club in cache["clubs"] else ""]
            done += 1
            log(f"  {pack or 'no pack'}: {cache['clubs'].get(club) or 'no club found'} (TM {pid}, card #{card})")
    except (cardfetch.Unavailable, tmfetch.Blocked) as e:
        log(f"Past clubs: stopped ({e}). The rest are tried on the next build.")
    if done:
        save(cache, path)
    return cache


def past_club(cache, card):
    return _known(cache, (cache["past"].get(card) or ("", ""))[1])


def refresh_released(rows, today, log, cache, limit=CARD_LIMIT, path=CACHE_PATH):
    queue = [row for row in rows if row["card"] not in cache["released"]][:limit]
    if not queue:
        log("Clubs at release: nothing to look up.")
        return cache
    log(f"Clubs at release: looking up {len(queue)} card(s).")
    releases, done = card_release.Releases(today.isoformat()), 0
    for row in queue:
        label = f"{row['name']} ({row['pos']}, TM {row['pid']}, card #{row['card']})"
        try:
            releases.load_clubs({row["current"]} - {""})
            club = releases.released_club(row, releases.moves(row["pid"]), releases.main(row["current"]))
        except card_release.Unknown as e:
            log(f"  fail {label}: {e}")
            continue
        found = releases.club(club)
        if found["country"]:
            cache["clubs"].setdefault(club, found["name"])
        cache["released"][row["card"]] = club if found["country"] else ""
        done += 1
        log(f"  {label}: {found['name'] or 'no club'}")
    if done:
        save(cache, path)
    return cache


def released_club(cache, card):
    return _known(cache, cache["released"].get(card))


def _is_reserve(name):
    return bool(RESERVE_TEAM_RE.search(name)) or any(t in clubs.RESERVE for t in clubs.fold(name).split())


def real_club(card_club, votes, names):
    target = clubs.canonical(card_club)
    reserve = _is_reserve(card_club)

    def best(ids):
        return min(ids, key=lambda i: (_is_reserve(names[i]) != reserve, -votes.get(i, 0), int(i)))

    same_name = [i for i, name in names.items() if clubs.fold(name) == clubs.fold(card_club)]
    if same_name:
        return best(same_name)
    likely = {i for i, name in names.items() if clubs.fold(name) == clubs.fold(target)}
    likely |= {i for i in votes if clubs.same_club(target, names[i])}
    if likely:
        return best(likely)
    if len(votes) == 1 and sum(votes.values()) >= 2:
        return next(iter(votes))
    if clubs.made_up(card_club):
        return None
    similar = [i for i, name in names.items() if clubs.same_club(target, name)]
    return similar[0] if len(similar) == 1 else None


def club_on_card(club, nations):
    return club if club and not clubs.is_unknown(club) and clubs.fold(club) not in nations else None


def resolve(rows, nations, names):
    nations = {clubs.fold(n) for n in nations}
    names = {i: name for i, name in names.items() if not clubs.is_unknown(name)}

    def on_card(club):
        return club_on_card(club, nations)

    votes = defaultdict(Counter)
    for club, current in rows:
        if on_card(club):
            votes[club].update([current] if current else [])
    known = {club: real_club(club, count, names) for club, count in votes.items()}
    shown, out = {}, []
    for club, current in rows:
        key = current
        if on_card(club):
            key = known[club] or "game-" + "-".join(clubs.fold(club).split())
            shown[key] = names.get(key) or club
        elif current:
            shown[key] = names[current]
        out.append(key)
    return out, shown
