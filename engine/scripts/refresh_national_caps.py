import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cachedb
import standard_numbers
import tmfetch
from common import nations, squadfile
from common.paths import DB_PATH

MAX_AGE_DAYS = 21


def starters_of(country, conn):
    path = nations.squad_path(country)
    if not path.is_file():
        return {}
    known = {(name, position): (str(pid), bool(recent)) for name, position, pid, recent in conn.execute(
        "SELECT name, position, player_id, recent FROM game_data JOIN players USING (player_id) WHERE country = ?",
        (country,))}
    rows = [row for row in squadfile.parse(path.read_text(encoding="utf-8"))
            if row["section"] == "starters" and row["player"]]
    return dict(known[key] for row in rows if (key := (row["player"], row["position"])) in known)


def due(starters, careers, today, max_age=MAX_AGE_DAYS):
    queue = []
    for pid, recent in starters.items():
        career = careers.get(pid) or {"clubs": []}
        checked = career.get("t") if all("captain" in row for row in career["clubs"]) else None
        age = (today - date.fromisoformat(checked)).days if checked else None
        if age is None or max_age is not None and age >= max_age:
            queue.append((age is not None, not recent, checked or "", pid))
    return [pid for *_, pid in sorted(queue)]


def refresh(pids, fetch=lambda pid: standard_numbers.national_career(pid, max_age=0)):
    failures = updated = 0
    for pid in pids:
        if fetch(pid) is None:
            failures += 1
            if failures == 3:
                print("Transfermarkt careers unavailable after three failed requests in a row.")
                break
            continue
        failures = 0
        updated += 1
    print(f"Read {updated} national-team career(s) from Transfermarkt, {len(pids)} due.")
    return updated


def add_births(pids, fetch=lambda batch: tmfetch.api_by_id("players", batch)):
    careers = cachedb.all_entries("tm_career")
    missing = [pid for pid in pids if pid in careers and not careers[pid].get("born")]
    for i in range(0, len(missing), tmfetch.API_BATCH):
        try:
            found = fetch(missing[i:i + tmfetch.API_BATCH])
        except tmfetch.Blocked as exc:
            print(f"Birth dates unavailable: {exc}")
            return
        for pid, player in found.items():
            if born := ((player.get("lifeDates") or {}).get("dateOfBirth") or "")[:10]:
                cachedb.put("tm_career", pid, {**careers[pid], "born": born})


def main():
    parser = argparse.ArgumentParser(description="Read starters' senior caps and captain markers from Transfermarkt.")
    parser.add_argument("nations", nargs="*", help="only read the missing careers of these nations' starters")
    parser.add_argument("--limit", type=int, default=3000)
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit must be nonnegative")
    starters = {}
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        for country in args.nations or nations.groups():
            for pid, recent in starters_of(country, conn).items():
                starters[pid] = recent or starters.get(pid, False)
    finally:
        conn.close()
    for country in args.nations:
        if starters and not (cachedb.get("tm_nation", country) or {}).get("id"):
            standard_numbers.nation_team(country)
    queue = due(starters, cachedb.all_entries("tm_career"), date.today(), None if args.nations else MAX_AGE_DAYS)
    refresh(queue[:args.limit])
    add_births(sorted(starters))


if __name__ == "__main__":
    main()
