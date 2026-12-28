import argparse
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import cachedb
import clubs
import reserve_store
import siteclubs
import tmfetch
from common import nations, playerfile, runlock
from common.files import write_atomic
from common.paths import DB_PATH
from fetch_game_data import load_player_id_map, resolve_row_id
from prune_moved_highlights import other_player

TYPES = {"Showtime", "BigTime", "Epic"}
RETIRED_CLUB = "123"
NO_CLUB = "515"
REMOVE = "remove"
CHANGES = {("Showtime", True): REMOVE, ("BigTime", True): "Epic", ("Epic", False): "BigTime"}


def retired(player, club_names):
    life = player.get("lifeDates") or {}
    club = siteclubs.current_club(player)
    if life.get("dateOfDeath") or life.get("isDateOfDeathUnknown") or club == RETIRED_CLUB:
        return True
    if club == NO_CLUB:
        return False
    name = club_names.get(club) or ""
    if clubs.is_unknown(name) or not any(letter.isalpha() for letter in name):
        return None
    return False


def judge(row, player, club_names):
    if not row["pid"]:
        return None, "player not identified yet"
    if not player:
        return None, f"Transfermarkt has no player {row['pid']}"
    wrong = other_player({"pid": row["pid"], "pos": row["position"]}, player)
    if wrong:
        return None, wrong
    status = retired(player, club_names)
    if status is None:
        return None, "Transfermarkt does not say whether the player is active"
    return CHANGES.get((row["card_type"], status)), ""


def fetch(pids):
    players, names = {}, {}
    for i in range(0, len(pids), tmfetch.API_BATCH):
        players.update(tmfetch.api_by_id("players", pids[i:i + tmfetch.API_BATCH]))
    ids = sorted({siteclubs.current_club(player) for player in players.values()} - {""}, key=int)
    for i in range(0, len(ids), tmfetch.API_BATCH):
        found = tmfetch.api_by_id("clubs", ids[i:i + tmfetch.API_BATCH])
        names.update({club: item.get("name") or "" for club, item in found.items()})
    return players, names


def reserve_key(row, card_type):
    return reserve_store.entry_key(row["name"], row["position"], card_type, row["rating"])


def collect():
    pools = {country: playerfile.read(nations.players_path(country)) for country in nations.select(())}
    if nations.RESERVE_PATH.is_file():
        pools[nations.RESERVE] = playerfile.read(nations.RESERVE_PATH)
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        name_map, ambiguous = load_player_id_map(conn)
        for country, rows in pools.items():
            for row in rows:
                if row["card_type"] not in TYPES:
                    continue
                if country == nations.RESERVE:
                    row["pid"] = (cachedb.get(reserve_store.STORE, reserve_key(row, row["card_type"])) or {}).get("pid")
                    continue
                try:
                    row["pid"] = resolve_row_id(conn, country, row, name_map, ambiguous, row["line"])
                except ValueError:
                    row["pid"] = None
    finally:
        conn.close()
    return pools


def changed_rows(rows, verdicts):
    kept = []
    for row in rows:
        verdict = verdicts.get(row["line"])
        if verdict != REMOVE:
            kept.append({**row, "card_type": verdict or row["card_type"]})
    return kept


def step(script, country):
    subprocess.run([sys.executable, str(ROOT / "scripts" / script), country], check=True,
                   env={**os.environ, runlock.HELD_ENV: "1"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def apply_nation(country, rows, verdicts):
    path = nations.players_path(country)
    before = path.read_bytes()
    playerfile.write(path, changed_rows(rows, verdicts))
    try:
        step("fetch_game_data.py", country)
        step("draft_gameplan.py", country)
    except subprocess.CalledProcessError as exc:
        write_atomic(path, before)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "fetch_game_data.py"), country],
                       env={**os.environ, runlock.HELD_ENV: "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return exc.stdout.strip() or str(exc)
    return None


def apply_reserve(rows, verdicts):
    for row in rows:
        new = verdicts.get(row["line"])
        if new in TYPES:
            old = reserve_key(row, row["card_type"])
            cachedb.put(reserve_store.STORE, reserve_key(row, new), cachedb.get(reserve_store.STORE, old))
            cachedb.delete(reserve_store.STORE, [old])
    playerfile.write(nations.RESERVE_PATH, changed_rows(rows, verdicts), playerfile.RESERVE_COLUMNS)


def run(dry_run=False, out=print):
    pools = collect()
    cards = [row for rows in pools.values() for row in rows if row["card_type"] in TYPES]
    players, club_names = fetch(sorted({row["pid"] for row in cards if row["pid"]}, key=int))
    failed = removed = changed = 0
    for country, rows in pools.items():
        verdicts, lines = {}, []
        for row in rows:
            if row["card_type"] not in TYPES:
                continue
            verdict, why = judge(row, players.get(row["pid"]), club_names)
            label = f"{country}: {row['name']} ({row['position']} {row['rating']:.2f}, {row['card_type']})"
            if why:
                out(f"- ? {label} not checked: {why}")
            elif verdict:
                verdicts[row["line"]] = verdict
                lines.append(f"- {label} " + ("removed: retired" if verdict == REMOVE else
                             f"is now {verdict}: {'retired' if verdict == 'Epic' else 'no longer retired'}"))
        if not verdicts:
            continue
        if not dry_run:
            problem = apply_reserve(rows, verdicts) if country == nations.RESERVE else apply_nation(country, rows, verdicts)
            if problem:
                failed += 1
                out(f"- ! {country} left unchanged: {problem}")
                continue
        gone = sum(verdict == REMOVE for verdict in verdicts.values())
        removed, changed = removed + gone, changed + len(verdicts) - gone
        for line in lines:
            out(line)
    out(f"{len(cards)} Showtime, BigTime and Epic cards checked: {removed} removed, {changed} changed type"
        + (" (dry run, nothing saved)" if dry_run else ""))
    if removed and not dry_run:
        runlock.prune_if_idle()
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description="Update Showtime, BigTime and Epic cards when a player retires or returns.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        failed = run(args.dry_run)
    except (tmfetch.Blocked, playerfile.FormatError) as exc:
        raise SystemExit(f"Nothing changed: {exc}") from exc
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    runlock.hold()
    main()
