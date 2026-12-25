import argparse
import json
import math
import os
import re
import sqlite3
import sys
import urllib.request
from collections import Counter
from datetime import date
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
from card_release import LOAN_RETURN, STORE, Releases, Unknown, fresh, shift
from common import playerfile, runlock
from common.nations import load_ranking, players_path, slug
from common.paths import DB_PATH
from common.report import announce
from efootball_build import card_key
from fetch_game_data import load_player_id_map, resolve_row_id
from jersey_fetch.names import normalize_name
from standard.data import load_aliases, load_card_cache
from update_ranking import USER_AGENT

CODES_PATH = ROOT / "data" / "fifa_codes.json"
CALENDAR_URL = "https://inside.fifa.com/associations/{code}/snapshot?gender=men"
WINDOW_TTL_DAYS = int(os.environ.get("EFOOTBALL_WINDOW_TTL_DAYS") or "14")
LOAN = "ACTIVE_LOAN_TRANSFER"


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


def last_arrival(moves, current):
    return next((move for move in reversed(moves) if move["to"] == current), None)


def loan_return(origin, current, moves):
    back = last_arrival(moves, current)
    return back["date"] if back and back["type"] == LOAN_RETURN and back["from"] == origin else None


class Sources(Releases):
    def __init__(self, today):
        super().__init__(today)
        self.site_cards = siteclubs.load()["cards"]
        self.codes = json.loads(CODES_PATH.read_text(encoding="utf-8"))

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


def highlight_rows(country, rows):
    cards, aliases = load_card_cache(), load_aliases(country)
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    out = []
    try:
        name_map, ambiguous = load_player_id_map(conn)
        known = {str(pid) for pid, in conn.execute("SELECT player_id FROM game_data WHERE country = ?", (country,))}
        for row in rows:
            if row["card_type"] != "Highlight":
                continue
            try:
                pid = resolve_row_id(conn, country, row, name_map, ambiguous, row["line"])
            except ValueError:
                pid = None
            hit = cards.get(card_key(country, row["name"], row["position"], "Highlight", row["rating"])) or {}
            out.append({"line": row["line"], "country": country, "name": row["name"], "pos": row["position"],
                        "rating": row["rating"], "pid": pid if pid in known else None,
                        "card": str(hit["id"]) if hit.get("id") else None, "ovr": hit.get("ovr"),
                        "asof": hit.get("asof"), "query": aliases.get(normalize_name(row["name"]), row["name"])})
    finally:
        conn.close()
    return out


def nation_names():
    countries = load_ranking()["countries"]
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


def prune_country(country, dry_run=False, today=None, out=print):
    path = players_path(country)
    file_rows = playerfile.read(path)
    rows = highlight_rows(country, file_rows)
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
        playerfile.write(path, [row for row in file_rows if row["line"] not in gone])
        announce("Highlight cards removed", [label(row, why) for row, why in groups["remove"]])
    return groups


def main(argv=None):
    parser = argparse.ArgumentParser(description="Remove Highlight rows of players who left the club on the card.")
    parser.add_argument("country")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        prune_country(slug(args.country), args.dry_run)
    except (OSError, playerfile.FormatError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    runlock.hold()
    main()
