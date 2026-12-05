import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cachedb

from jersey_fetch import espn
from jersey_fetch.constants import ESPN_TEAM_ID_OVERRIDES
from jersey_fetch.espn import espn_request_json, is_womens_espn_competition, lookup_espn_team
from jersey_fetch.names import normalize_name
from jersey_fetch.players_file import country_display_name

SCHEDULE_URL = "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/teams/{}/schedule"
SCOREBOARD_URL = "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
BOARD_DAYS = int(os.environ.get("ESPN_SCHEDULE_BOARD_DAYS", "8"))


def populated_nations():
    found = []
    for players_file in sorted(ROOT.glob("nations/*/*/*_players.txt")):
        lines = players_file.read_text(encoding="utf-8").splitlines()
        if any(line.strip() and not line.lstrip().startswith("#") and "," in line for line in lines):
            if players_file.parent.name not in found:
                found.append(players_file.parent.name)
    return found


def _kickoff(raw):
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (AttributeError, ValueError):
        return None


def _event(raw, team_id):
    comp = (raw.get("competitions") or [{}])[0]
    if not any(str((side.get("team") or {}).get("id")) == str(team_id) for side in comp.get("competitors", [])):
        return None
    league = raw.get("league") if isinstance(raw.get("league"), dict) else {}
    if any(is_womens_espn_competition(league.get(k)) for k in ("slug", "name", "abbreviation")):
        return None
    when = _kickoff(raw.get("date") or comp.get("date") or "")
    status = (comp.get("status") or raw.get("status") or {}).get("type") or {}
    if not raw.get("id") or when is None:
        return None
    state = "played" if status.get("completed") else (status.get("state") or "").lower()
    return {"id": str(raw["id"]), "date": when.strftime("%Y-%m-%dT%H:%MZ"), "name": raw.get("name") or "",
            "state": state}


def recent_boards(today):
    events = []
    for back in range(BOARD_DAYS):
        day = today - timedelta(days=back)
        try:
            board = espn_request_json(SCOREBOARD_URL, params={"dates": day.strftime("%Y%m%d"), "limit": 500})
        except requests.RequestException as exc:
            print(f"  {'schedule':<10} ! ESPN scoreboard {day.isoformat()} failed: {exc}")
            continue
        events.extend(board.get("events", []))
    return events


def team_id_for(slug, label):
    if normalize_name(label) not in ESPN_TEAM_ID_OVERRIDES:
        for kind in ("espn_schedule", "espn_lineup"):
            known = (cachedb.get(kind, slug) or {}).get("team_id")
            if known:
                return str(known)
    found = lookup_espn_team(label)
    return str(found) if found else None


def nation_entry(team_id, board):
    raw = []
    for params in ({"fixture": "true"}, {"limit": 100}):
        raw.extend(espn_request_json(SCHEDULE_URL.format(team_id), params=params).get("events", []))
    events = {}
    for item in raw + board:
        ev = _event(item, team_id)
        if ev and (ev["id"] not in events or ev["state"] == "played"):
            events[ev["id"]] = ev
    played = sorted((e for e in events.values() if e["state"] == "played"), key=lambda e: e["date"])
    upcoming = sorted((e for e in events.values() if e["state"] in ("pre", "in")), key=lambda e: e["date"])
    strip = lambda e: {k: e[k] for k in ("id", "date", "name")}
    return {"team_id": team_id, "last": strip(played[-1]) if played else None, "next": [strip(e) for e in upcoming]}


def main(argv):
    nations = argv or populated_nations()
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    board = recent_boards(now.date())
    changed = failed = 0
    for slug in nations:
        label = country_display_name(slug)
        team_id = team_id_for(slug, label)
        if not team_id:
            print(f"  {slug:<26} ! no ESPN team found for {label}")
            failed += 1
            continue
        try:
            entry = nation_entry(team_id, board)
        except requests.RequestException as exc:
            print(f"  {slug:<26} ! ESPN schedule failed: {exc}")
            failed += 1
            continue
        old = cachedb.get("espn_schedule", slug) or {}
        if {k: old.get(k) for k in entry} != entry:
            cachedb.put("espn_schedule", slug, {**entry, "t": now.replace(microsecond=0).isoformat()})
            changed += 1
        nxt = entry["next"][0] if entry["next"] else None
        more = f" (+{len(entry['next']) - 1} more)" if len(entry["next"]) > 1 else ""
        print(f"  {slug:<26} last {(entry['last'] or {}).get('date', 'none')[:10]:<10}  next "
              + (f"{nxt['date'][:10]} {nxt['name']}{more}" if nxt else "not scheduled on ESPN yet"))
    print(f"  {'schedule':<10} {len(nations)} nation(s), {changed} changed, {failed} failed, "
          f"{espn.REQUESTS[0]} ESPN requests, {time.monotonic() - started:.1f}s")
    return 1 if failed == len(nations) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
