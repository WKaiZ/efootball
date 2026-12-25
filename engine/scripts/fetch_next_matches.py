import os
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cachedb

from common import playerfile, squadfile
from common.nations import group_of, players_path, select, squad_path
from gameplan.squads import squad_count
from jersey_fetch import espn, lineup
from jersey_fetch.constants import ESPN_TEAM_ID_OVERRIDES
from jersey_fetch.espn import espn_request_json, is_womens_espn_competition, lookup_espn_team
from jersey_fetch.names import normalize_name
from jersey_fetch.players_file import country_display_name

SCHEDULE_URL = "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/teams/{}/schedule"
SCOREBOARD_URL = "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
BOARD_DAYS = int(os.environ.get("ESPN_SCHEDULE_BOARD_DAYS", "8"))
MAX_DUE = int(os.environ.get("MATCHDAY_MAX_NATIONS", "30"))
ENDED_WINDOW = timedelta(days=3)
FULL_EVERY = timedelta(days=float(os.environ.get("ESPN_SCHEDULE_FULL_DAYS", "7")))
FULL_MARK = "_full_refresh"
WAIT_HORIZON = timedelta(hours=float(os.environ.get("MATCHDAY_WAIT_HOURS", "24")))
WAKE_MARGIN = timedelta(minutes=1)


def populated_nations():
    return [nation for nation in select([])
            if playerfile.scan(players_path(nation).read_text(encoding="utf-8"))[0]]


def group_changed(nation):
    path = squad_path(nation)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return sum(bool(squadfile.TITLE.match(line)) for line in lines) != squad_count(group_of(nation))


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


def recent_boards(today, days=BOARD_DAYS):
    events = []
    for back in range(days):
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


def refresh(nations, now, board_days=BOARD_DAYS):
    started = time.monotonic()
    board = recent_boards(now.date(), board_days)
    changed = 0
    failed = []
    for slug in nations:
        label = country_display_name(slug)
        try:
            team_id = team_id_for(slug, label)
            if not team_id:
                print(f"  {slug:<26} ! no ESPN team found for {label}")
                failed.append(slug)
                continue
            entry = nation_entry(team_id, board)
        except requests.RequestException as exc:
            print(f"  {slug:<26} ! ESPN schedule failed: {exc}")
            failed.append(slug)
            continue
        old = cachedb.get("espn_schedule", slug) or {}
        if {k: old.get(k) for k in entry} != entry:
            cachedb.put("espn_schedule", slug, {**entry, "t": now.replace(microsecond=0).isoformat()})
            changed += 1
        nxt = entry["next"][0] if entry["next"] else None
        more = f" (+{len(entry['next']) - 1} more)" if len(entry["next"]) > 1 else ""
        print(f"  {slug:<26} last {(entry['last'] or {}).get('date', 'none')[:10]:<10}  next "
              + (f"{nxt['date'][:10]} {nxt['name']}{more}" if nxt else "not scheduled on ESPN yet"))
    print(f"  {'schedule':<10} {len(nations)} nation(s), {changed} changed, {len(failed)} failed, "
          f"{espn.REQUESTS[0]} ESPN requests, {time.monotonic() - started:.1f}s")
    return failed


def ended(sched, now):
    for ev in (sched or {}).get("next") or []:
        kickoff = _kickoff(ev.get("date") or "")
        if kickoff and kickoff + lineup.RESULT_DELAY <= now <= kickoff + ENDED_WINDOW:
            return True
    return False


def next_due(nations, since, now):
    kickoffs = [_kickoff(ev.get("date") or "") for slug in nations
                for ev in (cachedb.get("espn_schedule", slug) or {}).get("next") or []]
    times = [kickoff + lineup.RESULT_DELAY for kickoff in kickoffs if kickoff]
    return min((t for t in times if since < t <= now + WAIT_HORIZON), default=None)


def full_refresh(nations, now):
    failed = refresh(nations, now)
    if len(failed) < len(nations):
        cachedb.put("espn_schedule", FULL_MARK, {"t": now.replace(microsecond=0).isoformat(), "retry": failed})
    return failed


def full_due(now):
    last = _kickoff((cachedb.get("espn_schedule", FULL_MARK) or {}).get("t") or "")
    return last is None or now - last >= FULL_EVERY


def due(named, now):
    nations = named or populated_nations()
    finished = [slug for slug in nations if ended(cachedb.get("espn_schedule", slug), now)]
    if full_due(now):
        all_nations = populated_nations()
        if all_nations and len(full_refresh(all_nations, now)) == len(all_nations):
            raise SystemExit("ESPN schedule refresh failed for every nation")
    else:
        mark = cachedb.get("espn_schedule", FULL_MARK) or {}
        retry = mark.get("retry") or []
        targets = list(dict.fromkeys([*finished, *retry]))
        if targets:
            failed = refresh(targets, now, board_days=4)
            cachedb.put("espn_schedule", FULL_MARK, {**mark, "retry": failed})
    picked = []
    for slug in nations:
        completed = cachedb.get("matchday", slug) or {}
        last = (cachedb.get("espn_schedule", slug) or {}).get("last")
        if (completed.get("retry") or lineup.needs_refetch(slug)
                or (completed.get("event_id") and lineup.newer_match(last, completed))):
            picked.append(slug)
    regrouped = [slug for slug in named or select([]) if group_changed(slug)]
    if regrouped:
        print(f"  {'due':<10} group changed since the last draft: {' '.join(regrouped)}")
    picked = list(dict.fromkeys([*picked, *regrouped]))
    if len(picked) > MAX_DUE:
        print(f"  {'due':<10} {len(picked)} nation(s) due; refetching {MAX_DUE} now, the rest next run")
    print(f"  {'due':<10} {' '.join(picked[:MAX_DUE]) or 'none'}")
    return picked[:MAX_DUE]


def main(argv):
    now = datetime.now(timezone.utc)
    if len(argv) == 2 and argv[0] in ("--complete", "--retry"):
        slug = argv[1]
        if argv[0] == "--retry":
            cachedb.put("matchday", slug, {"retry": True})
            return 0
        entry = cachedb.get("espn_lineup", slug) or {}
        last = (cachedb.get("espn_schedule", slug) or {}).get("last")
        if not entry or lineup.needs_refetch(slug) or lineup.newer_match(last, entry):
            print(f"{slug}: latest lineup still outstanding", file=sys.stderr)
            return 1
        cachedb.put("matchday", slug, {k: entry.get(k) for k in ("event_id", "date")})
        return 0
    if len(argv) == 2 and argv[0] == "--next-due":
        since = datetime.fromtimestamp(int(argv[1]), timezone.utc)
        target = next_due(populated_nations(), since, now)
        print(int((target + WAKE_MARGIN).timestamp()) if target else "")
        return 0
    if argv[:1] == ["--due"]:
        with redirect_stdout(sys.stderr):
            picked = due(argv[1:], now)
        print(" ".join(picked))
        return 0
    if argv:
        return int(bool(refresh(argv, now)))
    nations = populated_nations()
    return int(bool(full_refresh(nations, now)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
