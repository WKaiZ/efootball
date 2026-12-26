import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import squad_tactics
from common.files import read_optional_json, write_atomic
from jersey_fetch.transfermarkt import fetch_national_career_history

SQUADS_PATH = ROOT.parent / "docs" / "squads.json"
POOLS_PATH = SQUADS_PATH.with_name("players.json")
INTERVAL = 1.2


def refresh(countries, pools, records, nations, limit, today, fetch=fetch_national_career_history, pause=time.sleep):
    candidates = defaultdict(dict)
    for country in countries:
        cid = country["id"]
        team = nations.get(cid, {}).get("id")
        if not team:
            continue
        recent = {p["name"] for p in pools.get(cid, []) if p.get("recent")}
        for lineup in squad_tactics.starter_groups(country).values():
            for player in lineup:
                pid = (player.get("tm") or "").rsplit("/", 1)[-1]
                if pid.isdigit():
                    candidates[pid][cid] = (str(team), player["name"] in recent)

    due = []
    for pid, entries in candidates.items():
        priority = []
        for cid, (_, recent) in entries.items():
            saved = records.get(cid, {}).get(pid)
            checked = saved[1] if isinstance(saved, list) else ""
            known = saved[0] if isinstance(saved, list) else saved
            cutoff = today - timedelta(days=21 if recent else 180)
            if not checked or checked <= cutoff.isoformat():
                priority.append((not recent, known is not None, checked))
        if priority:
            due.append((min(priority), pid))
    due.sort()
    failures = updated = 0
    for i, (_, pid) in enumerate(due[:limit]):
        if i:
            pause(INTERVAL)
        data = fetch(pid)
        if not isinstance(data, dict) or not isinstance(data.get("history"), list):
            failures += 1
            if failures >= 3:
                print("Transfermarkt career history unavailable after three consecutive requests.")
                break
            continue
        failures = 0
        rows = {str(r["clubId"]): r["gamesPlayed"] for r in data["history"]
                if r.get("clubId") and type(r.get("gamesPlayed")) is int and r["gamesPlayed"] >= 0}
        for cid, (team, _) in candidates[pid].items():
            country = records.setdefault(cid, {})
            previous = country.get(pid)
            count = rows.get(team, previous[0] if isinstance(previous, list) else previous)
            country[pid] = [count, today.isoformat()]
        updated += 1
    print(f"Checked {updated} senior national careers out of {len(due)} due.")
    return updated


def update_captains(data, caps_inputs):
    for country in data["countries"]:
        caps = squad_tactics.senior_caps(country, caps_inputs)
        for squad, starters in squad_tactics.starter_groups(country).items():
            if tactics := country.get("tactics", {}).get(squad):
                name, basis = squad_tactics.captain(starters, caps)
                tactics["captain"] = name
                tactics["captainBasis"] = basis


def main():
    parser = argparse.ArgumentParser(description="Refresh senior caps and squad captain selections.")
    parser.add_argument("--limit", type=int, default=650)
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit must be nonnegative")
    data = read_optional_json(SQUADS_PATH)
    pools = read_optional_json(POOLS_PATH)["countries"]
    records, nations, careers = squad_tactics.caps_context()
    if refresh(data["countries"], pools, records, nations, args.limit, date.today()):
        lines = [f"{json.dumps(cid)}: {json.dumps(caps, separators=(',', ':'), sort_keys=True)}"
                 for cid, caps in sorted(records.items())]
        write_atomic(squad_tactics.CAPS_PATH, "{\n" + ",\n".join(lines) + "\n}\n")
    update_captains(data, (records, nations, careers))
    write_atomic(SQUADS_PATH, json.dumps(data, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
