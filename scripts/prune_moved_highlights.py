import argparse
import json
import math
import os
import re
import sqlite3
import sys
import urllib.request
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import cachedb
import cardfetch
import clubs
import efhub
import siteclubs
import tmfetch
from common import runlock
from common.paths import DB_PATH
from efootball_build import card_key, norm
from fetch_game_data import load_player_id_map, parse_line, resolve_players_file, resolve_row_id
from standard.data import load_aliases, load_card_cache
from standard.write import atomic_bytes
from update_ranking import USER_AGENT

STORE = "highlight_club"
CODES_PATH = ROOT / "data" / "fifa_codes.json"
RANKING_PATH = ROOT / "nations" / "ranking.json"
CALENDAR_URL = "https://inside.fifa.com/associations/{code}/snapshot?gender=men"
WINDOW_TTL_DAYS = int(os.environ.get("EFOOTBALL_WINDOW_TTL_DAYS") or "14")
UNDATED_RETRY_DAYS = int(os.environ.get("EFOOTBALL_UNDATED_RETRY_DAYS") or "14")
FIRST_CARDS = "2021-09-01"
PAPER_RETURN_DAYS = 120
LOAN = "ACTIVE_LOAN_TRANSFER"
LOAN_RETURN = "RETURNED_FROM_PREVIOUS_LOAN"


class Unknown(Exception):
    pass


def shift(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def fresh(day, today, days):
    return bool(day) and shift(day, days) > today


def parse_windows(page):
    m = re.search(r'"transferRegistrationCalendar":', page)
    if not m:
        return {}
    calendar, _ = json.JSONDecoder().raw_decode(page, m.end())
    out = {}
    for line in ((calendar or {}).get("men") or {}).get("timelineData") or []:
        for group in line.get("data") or []:
            for item in group.get("timelineItems") or []:
                if "Registration" in str(item.get("id")) and item.get("startDate") and item.get("endDate"):
                    out[item["id"]] = [item["startDate"][:10], item["endDate"][:10]]
    return out


def fetch_windows(code):
    request = urllib.request.Request(CALENDAR_URL.format(code=code),
                                     headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return parse_windows(response.read().decode("utf-8", "replace"))
        except (OSError, ValueError) as e:
            if attempt == 2:
                raise Unknown(f"FIFA did not answer for {code} ({type(e).__name__})") from e


def deadline(windows, returned):
    return min([end for _start, end in windows.values() if end >= returned] + [shift(returned, 365)])


def moves_of(history, main, today):
    out = []
    for item in reversed(((history or {}).get("history") or {}).get("terminated") or []):
        details = item.get("details") or {}
        day = str(details.get("date") or "")[:10]
        if not day or day > today or details.get("isPending"):
            continue
        src, dst = (main(str((item.get(side) or {}).get("clubId") or ""))
                    for side in ("transferSource", "transferDestination"))
        if src != dst:
            out.append({"date": day, "from": src, "to": dst, "type": (item.get("typeDetails") or {}).get("type") or ""})
    return join_stays(in_order(out))


def in_order(moves):
    left, out = sorted(moves, key=lambda move: move["date"]), []
    while left:
        same_day = [move for move in left if move["date"] == left[0]["date"]]
        arrivals = {move["to"] for move in same_day}
        follows = [move for move in same_day if out and move["from"] == out[-1]["to"]]
        starts = [move for move in same_day if move["from"] not in arrivals]
        move = (follows or starts or same_day)[0]
        left.remove(move)
        out.append(move)
    return out


def join_stays(moves):
    out = []
    for move in moves:
        back = out[-1] if out else None
        if (len(out) > 1 and back["type"] == LOAN_RETURN and (back["from"], back["to"]) == (move["to"], move["from"])
                and move["date"] <= shift(back["date"], PAPER_RETURN_DAYS)):
            out.pop()
            out[-1] = {**out[-1], "type": move["type"]}
        else:
            out.append(move)
    return out


def release_club(moves, current, released_by):
    for move in reversed(moves):
        if move["date"] <= FIRST_CARDS or not released_by(shift(move["date"], -1)):
            return move["to"]
    return moves[0]["from"] if moves else current


def last_arrival(moves, current):
    return next((move for move in reversed(moves) if move["to"] == current), None)


def loan_return(origin, current, moves):
    back = last_arrival(moves, current)
    return back["date"] if back and back["type"] == LOAN_RETURN and back["from"] == origin else None


class Sources:
    def __init__(self, today):
        self.today = today
        self.down = {}
        self.lists = {}
        self.histories = {}
        self.site_cards = siteclubs.load()["cards"]
        self.codes = json.loads(CODES_PATH.read_text(encoding="utf-8"))

    def ask(self, site, call):
        if site in self.down:
            raise Unknown(self.down[site])
        try:
            try:
                return call()
            except tmfetch.Blocked:
                return call()
        except (tmfetch.Blocked, efhub.Blocked, cardfetch.Unavailable) as e:
            self.down[site] = f"{site} did not answer ({e})"
            raise Unknown(self.down[site]) from e
        except efhub.EfhubError as e:
            raise Unknown(f"{site}: {e}") from e

    def card(self, card_id):
        return cachedb.get(STORE, f"card|{card_id}") or {}

    def save_card(self, card_id, **values):
        cachedb.put(STORE, f"card|{card_id}", {**self.card(card_id), **values})

    def team(self, row, same_player):
        for card_id in same_player:
            if "team" not in self.card(card_id) and card_id in self.site_cards:
                self.save_card(card_id, team=self.site_cards[card_id])
        if "team" not in self.card(row["card"]):
            page = self.ask("efHUB", lambda: efhub._fetch(efhub.PLAYER_URL.format(id=row["card"])))
            teams = siteclubs.parse_card_teams(page)
            for card_id in same_player:
                if card_id in teams:
                    self.save_card(card_id, team=teams[card_id])
        entry = self.card(row["card"])
        if "team" not in entry:
            raise Unknown("card not found on efHUB")
        return entry["team"]

    def to_fetch(self, rows):
        return len({row["pid"] for row in rows if row.get("card") and row.get("pid")
                    and "team" not in self.card(row["card"]) and row["card"] not in self.site_cards})

    def current_players(self, pids):
        out = {}
        for i in range(0, len(pids), tmfetch.API_BATCH):
            batch = pids[i:i + tmfetch.API_BATCH]
            found = self.ask("Transfermarkt", lambda: tmfetch.api_by_id("players", batch))
            out.update(found)
        return out

    def load_clubs(self, ids):
        missing = sorted({i for i in ids if i and i != "0" and not cachedb.get(STORE, f"club|{i}")}, key=int)
        for i in range(0, len(missing), tmfetch.API_BATCH):
            batch = missing[i:i + tmfetch.API_BATCH]
            found = self.ask("Transfermarkt", lambda: tmfetch.api_by_id("clubs", batch))
            for club_id, club in found.items():
                base = club.get("baseDetails") or {}
                main = str(base.get("mainClubId") or "0")
                cachedb.put(STORE, f"club|{club_id}", {"name": club.get("name") or "", "country": base.get("countryId") or 0,
                                                       "main": club_id if main == "0" else main})
        mains = {self.main(i) for i in ids}
        if any(i and not cachedb.get(STORE, f"club|{i}") for i in mains - set(ids)):
            self.load_clubs(mains)

    def club(self, club_id):
        return cachedb.get(STORE, f"club|{club_id}") or {"name": "", "country": 0, "main": club_id}

    def main(self, club_id):
        return self.club(club_id)["main"]

    def moves(self, pid):
        if pid not in self.histories:
            self.histories[pid] = self.fetch_moves(pid)
        return self.histories[pid]

    def fetch_moves(self, pid):
        history = self.ask("Transfermarkt", lambda: tmfetch.api_json(f"/transfer/history/player/{pid}"))
        items = ((history or {}).get("history") or {}).get("terminated") or []
        self.load_clubs({str((item.get(side) or {}).get("clubId") or "")
                         for item in items for side in ("transferSource", "transferDestination")})
        return moves_of(history, self.main, self.today)

    def released_by(self, row, day):
        if row["asof"] and row["asof"] <= day:
            return True
        for by_name in (True, False):
            if self.on_list(row, by_name, since=shift(day, 1)):
                return False
            if self.on_list(row, by_name, as_of=day):
                return True
        self.save_card(row["card"], undated=self.today)
        raise Unknown("release date not found on pesdb")

    def on_list(self, row, by_name, **dates):
        exact = (row["pos"], row["ovr"]) if not by_name or " " not in row["query"] else (None, None)
        key = (row["query"] if by_name else row["country"], *exact, *sorted(dates.items()))
        ids, pages, more = self.lists.get(key, (set(), 0, True))
        while row["card"] not in ids and more and pages < cardfetch.MAX_PAGES:
            pages += 1
            found, more = self.ask("pesdb", lambda: self.card_page(row, by_name, pages, exact, dates))
            ids |= {card["id"] for card in found}
            self.lists[key] = (ids, pages, more)
        return row["card"] in ids

    def card_page(self, row, by_name, page, exact, dates):
        cardfetch._pace(cardfetch.LIST_MIN_INTERVAL)
        if by_name:
            return cardfetch.search(row["query"], exact[0], page, ovr=exact[1], **dates)
        nation, fetched = cardfetch.nation_id(row["country"])
        if fetched:
            cardfetch._pace(cardfetch.LIST_MIN_INTERVAL)
        if not nation:
            return [], False
        return cardfetch.search(None, exact[0], page, nation=nation, ovr=exact[1], **dates)

    def released_club(self, row, moves, current):
        entry = self.card(row["card"])
        if entry.get("released"):
            return entry["released"]
        if fresh(entry.get("undated"), self.today, UNDATED_RETRY_DAYS):
            raise Unknown("release date not found on pesdb")
        club = release_club(moves, current, lambda day: self.released_by(row, day))
        self.save_card(row["card"], released=club)
        return club

    def deadline(self, club_id, returned):
        if shift(returned, 365) < self.today:
            return shift(returned, 365)
        code = self.codes.get(str(self.club(club_id)["country"]))
        if not code:
            raise Unknown(f"no FIFA code for the country of {self.club(club_id)['name']}")
        entry = cachedb.get(STORE, f"window|{code}") or {}
        if not fresh(entry.get("t"), self.today, WINDOW_TTL_DAYS):
            try:
                entry = {"t": self.today, "windows": {**entry.get("windows", {}), **fetch_windows(code)}}
                cachedb.put(STORE, f"window|{code}", entry)
            except Unknown:
                if not entry:
                    raise
        return deadline(entry["windows"], returned)


def is_club(team, nations):
    return bool(team) and not clubs.is_unknown(team) and clubs.fold(team) not in nations


def judge(row, team, current_id, sources, nations):
    current = sources.main(current_id)

    def plays_for(club_id):
        return any(clubs.same_club(team, sources.club(i)["name"]) for i in {club_id, sources.main(club_id)})

    if not current_id or not sources.club(current_id)["country"]:
        return "unclear", f"no club now ({sources.club(current_id)['name'] or 'not on Transfermarkt'})"
    if is_club(team, nations) and plays_for(current_id):
        return "keep", ""
    if sources.card(row["card"]).get("released") == current:
        return "keep", ""
    moves = sources.moves(row["pid"])
    if moves and moves[-1]["to"] != current:
        return "unclear", "transfer history does not end at the current club"
    origin = None
    if is_club(team, nations) and (not clubs.made_up(team) or clubs.alias_for(team)):
        origin = next((move["from"] for move in reversed(moves) if plays_for(move["from"])), None)
    by_release = origin is None
    if by_release:
        origin = sources.released_club(row, moves, current)
    if origin == current or by_release and not sources.club(origin)["country"]:
        return "keep", ""
    here, there = sources.club(current)["name"], sources.club(origin)["name"] or team
    card = f"{team or 'no club'} card released while at {there}" if by_release else f"{there} card"
    returned = loan_return(origin, current, moves)
    if returned:
        until = sources.deadline(current, returned)
        if sources.today <= until:
            return "wait", f"{card}, back at {here} from loan since {returned}; kept until {until}"
        return "remove", f"{card}, back at {here} from loan since {returned}; deadline passed on {until}"
    arrival = last_arrival(moves, current)
    if arrival is None:
        return "unclear", f"{card}, no transfer to {here} on Transfermarkt"
    how = "on loan at" if arrival["type"] == LOAN else "now at"
    return "remove", f"{card}, {how} {here} since {arrival['date']}"


def highlight_rows(country, lines):
    cards, aliases = load_card_cache(), load_aliases(country)
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    rows = []
    try:
        name_map, ambiguous = load_player_id_map(conn)
        known = {str(pid) for pid, in conn.execute("SELECT player_id FROM game_data WHERE country = ?", (country,))}
        for n, line in enumerate(lines, start=1):
            text = line.strip()
            ok, data = parse_line(text, n) if text and not text.startswith("#") else (False, None)
            if not ok or data["card_type"].lower() != "highlight":
                continue
            try:
                pid = resolve_row_id(conn, country, data, name_map, ambiguous, n)
            except ValueError:
                pid = None
            hit = cards.get(card_key(country, data["name"], data["position"], "Highlight", data["rating"])) or {}
            rows.append({"line": n, "country": country, "name": data["name"], "pos": data["position"],
                         "rating": data["rating"], "pid": pid if pid in known else None,
                         "card": str(hit["id"]) if hit.get("id") else None, "ovr": hit.get("ovr"),
                         "asof": hit.get("asof"), "query": aliases.get(norm(data["name"]), data["name"])})
    finally:
        conn.close()
    return rows


def nation_names():
    countries = json.loads(RANKING_PATH.read_text(encoding="utf-8"))["countries"]
    names = {c["name"] for c in countries} | {c["id"].replace("-", " ") for c in countries}
    return {clubs.fold(name) for name in names | set(cardfetch.NATION_LABELS.values())}


def check(rows, sources, nations):
    ready = [row for row in rows if row["pid"] and row["card"]]
    results = [(row, "unclear", "new row, checked on the next run" if not row["pid"] else "card not identified yet")
               for row in rows if row not in ready]
    if not ready:
        return results
    try:
        players = sources.current_players(sorted({row["pid"] for row in ready}, key=int))
        current = {pid: siteclubs.current_club(player) for pid, player in players.items()}
        sources.load_clubs(set(current.values()))
    except Unknown as e:
        return results + [(row, "unclear", str(e)) for row in ready]
    for row in ready:
        wrong = other_player(row, players.get(row["pid"], {}))
        if wrong:
            results.append((row, "unclear", wrong))
            continue
        try:
            team = sources.team(row, [r["card"] for r in ready if r["pid"] == row["pid"]])
            results.append((row, *judge(row, team, current.get(row["pid"], ""), sources, nations)))
        except Unknown as e:
            results.append((row, "unclear", str(e)))
    return results


def other_player(row, player):
    role = player.get("attributes") or {}
    if not role.get("positionGroup") or (role["positionGroup"] == "GOALKEEPER") == (row["pos"] == "GK"):
        return None
    found = (role.get("position") or {}).get("name") or role["positionGroup"].title()
    return f"linked to Transfermarkt {row['pid']}, a {found}; add an override for the right player"


def label(row, why):
    return f"{row['name']} ({row['pos']} {row['rating']:.2f}): {why}"


def prune_country(country, dry_run=False, report=None, today=None, out=print):
    path = resolve_players_file(country)
    text = Path(path).read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    rows = highlight_rows(country, lines)
    sources = Sources(today or date.today().isoformat())
    count = sources.to_fetch(rows)
    if count:
        out(f"  {'highlight':<10} looking up the club on the cards of {count} player(s) on efHUB, "
            f"about {math.ceil(count * efhub.MIN_INTERVAL)} s")
        sys.stdout.flush()
    results = check(rows, sources, nation_names()) if rows else []
    groups = {kind: [(row, why) for row, verdict, why in results if verdict == kind]
              for kind in ("remove", "wait", "unclear")}
    verb = "would be removed" if dry_run else "removed"
    out(f"  {'highlight':<10} {len(rows)} card(s): {len(groups['remove'])} {verb}, {len(groups['wait'])} kept until "
        f"the transfer deadline, {len(groups['unclear'])} not decided")
    for kind, sign in (("remove", "-"), ("wait", "~"), ("unclear", "?")):
        reasons = Counter(why for _row, why in groups[kind])
        for why, count in reasons.items():
            if count > 3:
                out(f"  {'':<10} {sign} {count} cards: {why}")
        for row, why in groups[kind]:
            if reasons[why] <= 3:
                out(f"  {'':<10} {sign} {label(row, why)}")
    if groups["remove"] and not dry_run:
        gone = {row["line"] for row, _why in groups["remove"]}
        kept = "".join(line for n, line in enumerate(lines, start=1) if n not in gone)
        atomic_bytes(path, kept.encode("utf-8"))
        if report:
            shown = ["  Highlight cards removed"] + [f"    {label(row, why)}" for row, why in groups["remove"]]
            Path(report).write_text("\n".join(shown) + "\n", encoding="utf-8")
    return groups


def main(argv=None):
    parser = argparse.ArgumentParser(description="Remove Highlight rows of players who left the club on the card.")
    parser.add_argument("country")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report")
    args = parser.parse_args(argv)
    prune_country(os.path.basename(os.path.normpath(args.country.strip())), args.dry_run, args.report)


if __name__ == "__main__":
    runlock.hold()
    main()
