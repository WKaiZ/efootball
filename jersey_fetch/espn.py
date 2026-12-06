import functools
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from jersey_fetch.constants import (
    EXCLUDE_FROM_ESPN_RECENT,
    ESPN_EVENT_PLAYER_NAME_OVERRIDES,
    ESPN_TEAM_ID_OVERRIDES,
    ESPN_TEAM_NAME_ALIASES,
    HEADERS,
)
from jersey_fetch.matching import (
    compatible_name_tokens,
    espn_lineup_role,
    espn_local_matches_full_aliases,
    espn_local_name_match_score,
    espn_local_name_match_tiebreak,
    espn_roster_role_compatible,
    espn_skip_mononym_role_mismatch,
)
from jersey_fetch.names import normalize_name, nation_label_variants, player_name_alias_variants

REQUESTS = [0]


def espn_request_json(url, params=None, timeout=None):
    if timeout is None:
        timeout = float(os.environ.get("ESPN_REQUEST_TIMEOUT", "30"))
    max_retries = max(1, int(os.environ.get("ESPN_REQUEST_RETRIES", "5")))
    base_delay = float(os.environ.get("ESPN_RETRY_BACKOFF_SEC", "1.0"))
    retry_status = {429, 502, 503, 504}
    for attempt in range(max_retries):
        REQUESTS[0] += 1
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError):
            if attempt >= max_retries - 1:
                raise
            time.sleep(min(base_delay * (2**attempt), 30.0))
            continue
        if r.status_code in retry_status and attempt < max_retries - 1:
            time.sleep(min(base_delay * (2**attempt), 30.0))
            continue
        r.raise_for_status()
        return r.json()


def is_womens_espn_competition(text):
    low = (text or "").strip().lower()
    if "wworldq" in low:
        return False
    return any(
        (marker in low for marker in ("women", "women's", "womens", "wworld", "wwc", "shebelieves", "femen", "femin"))
    )

@functools.lru_cache(maxsize=128)
def espn_team_slug(team_id):
    try:
        data = espn_request_json(f"https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/teams/{team_id}")
        return (data.get("team") or {}).get("slug") or ""
    except requests.RequestException:
        return ""

def is_espn_womens_national_team_id(team_id):
    slug = espn_team_slug(str(team_id))
    return bool(slug) and (slug.endswith(".w") or "women" in slug.lower())

def _espn_team_match_names(country_label):
    return nation_label_variants(country_label)

def _espn_team_search_queries(country_label):
    country_key = normalize_name(country_label)
    queries = []
    for _canonical, aliases in ESPN_TEAM_NAME_ALIASES.items():
        group_norm = {normalize_name(_canonical), *[normalize_name(alias) for alias in aliases]}
        if country_key not in group_norm:
            continue
        for name in (country_label, *aliases):
            queries.extend([f"{name} national team", name])
        break
    queries.extend([f"{country_label} national team", country_label])
    seen_queries = set()
    unique_queries = []
    for query in queries:
        query_key = normalize_name(query)
        if query_key in seen_queries:
            continue
        seen_queries.add(query_key)
        unique_queries.append(query)
    return unique_queries

def lookup_espn_team(country_label):
    country_key = normalize_name(country_label)
    if country_key in ESPN_TEAM_ID_OVERRIDES:
        return ESPN_TEAM_ID_OVERRIDES[country_key]
    match_names = _espn_team_match_names(country_label)
    unique_queries = _espn_team_search_queries(country_label)
    best = None
    for query in unique_queries:
        try:
            data = espn_request_json("https://site.web.api.espn.com/apis/common/v3/search", params={"query": query})
        except requests.RequestException:
            continue
        for item in data.get("items", []):
            if item.get("type") != "team" or item.get("sport") != "soccer":
                continue
            name = item.get("displayName", "")
            name_norm = normalize_name(name)
            if name_norm not in match_names:
                continue
            tid = str(item.get("id") or "")
            league = (item.get("league") or "").lower()
            if is_womens_espn_competition(league):
                continue
            if tid and is_espn_womens_national_team_id(tid):
                continue
            score = 0
            if league == "fifa.world":
                score += 100
            elif league.startswith("fifa."):
                score += 50
            if normalize_name(query) in match_names:
                score += 10
            if best is None or score > best[0]:
                best = (score, tid)
        if best is not None and best[0] >= 100:
            break
    return best[1] if best else None

def build_espn_player_aliases(player_entry):
    athlete = player_entry.get("athlete", {}) or {}
    aliases = set()
    for raw in (
        athlete.get("fullName"),
        athlete.get("displayName"),
        athlete.get("shortName"),
        athlete.get("lastName"),
    ):
        if raw:
            aliases.add(normalize_name(raw))
    fn = (athlete.get("firstName") or "").strip()
    ln = (athlete.get("lastName") or "").strip()
    if fn and ln:
        aliases.add(normalize_name(f"{fn} {ln}"))
    elif ln:
        ln_norm = normalize_name(ln)
        for name_field in ("fullName", "displayName", "shortName"):
            partial = (athlete.get(name_field) or "").strip()
            if not partial:
                continue
            partial_norm = normalize_name(partial)
            if ln_norm in partial_norm.split():
                continue
            if len(partial_norm.split()) == 1:
                aliases.add(normalize_name(f"{partial} {ln}"))
                break
    return {alias for alias in aliases if alias}

def fetch_espn_athlete_role(athlete_id):
    if not athlete_id:
        return None
    try:
        data = espn_request_json(
            f"https://site.web.api.espn.com/apis/common/v3/sports/soccer/athletes/{athlete_id}"
        )
    except requests.RequestException:
        return None
    athlete = data.get("athlete", {})
    position = athlete.get("position", {}) or {}
    abbr = position.get("abbreviation")
    if abbr in {"G", "D", "M", "F"}:
        return abbr
    return None

def _espn_event_team_lineup_datetime(team_id, event, now_utc):
    comp = (event.get("competitions") or [{}])[0]
    status_type = comp.get("status", {}).get("type", {}) or {}
    completed = bool(status_type.get("completed"))
    state = (status_type.get("state") or "").lower()
    if not completed and state != "in":
        return None
    raw = event.get("date") or comp.get("date")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt > now_utc:
        return None
    for side in comp.get("competitors", []):
        if str((side.get("team") or {}).get("id")) == str(team_id):
            return dt
    return None

def _merge_scoreboard_day(team_id, day, now_utc, event_times, timeout):
    dates_param = day.strftime("%Y%m%d")
    board = espn_request_json(
        "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard",
        params={"dates": dates_param, "limit": 500},
        timeout=timeout,
    )
    for event in board.get("events", []):
        dt = _espn_event_team_lineup_datetime(team_id, event, now_utc)
        if dt is None:
            continue
        eid = str(event.get("id") or "")
        if not eid:
            continue
        prev = event_times.get(eid)
        if prev is None or dt > prev:
            event_times[eid] = dt


def _scan_scoreboard_days(team_id, start_day, end_day, now_utc, event_times, timeout):
    if start_day > end_day:
        return 0
    failed = 0
    day = end_day
    while day >= start_day:
        try:
            _merge_scoreboard_day(team_id, day, now_utc, event_times, timeout)
        except requests.HTTPError as exc:
            failed += 1
            status = getattr(exc.response, "status_code", None)
            if status not in (400, 404) and failed <= 3:
                print(f"  {'lineup':<10} ! ESPN scoreboard failed for {day.strftime('%Y%m%d')}: {exc}")
        except requests.RequestException as exc:
            failed += 1
            if failed <= 3:
                print(f"  {'lineup':<10} ! ESPN scoreboard failed for {day.strftime('%Y%m%d')}: {exc}")
        day -= timedelta(days=1)
    return failed


def completed_espn_events_for_team(team_id, max_days_back=120):
    now = datetime.now(timezone.utc)
    event_times = {}
    latest_sched_dt = None
    schedule_timeout = float(os.environ.get("ESPN_SCHEDULE_TIMEOUT", "30"))
    scoreboard_timeout = float(
        os.environ.get("ESPN_SCOREBOARD_TIMEOUT", os.environ.get("ESPN_REQUEST_TIMEOUT", "30"))
    )
    recent_scoreboard_days = max(
        1, int(os.environ.get("ESPN_SCOREBOARD_RECENT_DAYS", "14"))
    )
    try:
        schedule = espn_request_json(
            f"https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/teams/{team_id}/schedule",
            params={"limit": 100},
            timeout=schedule_timeout,
        )
        for event in schedule.get("events", []):
            dt = _espn_event_team_lineup_datetime(team_id, event, now)
            if dt is None:
                continue
            eid = event.get("id")
            if not eid:
                continue
            eid = str(eid)
            prev = event_times.get(eid)
            if prev is None or dt > prev:
                event_times[eid] = dt
            if latest_sched_dt is None or dt > latest_sched_dt:
                latest_sched_dt = dt
    except requests.RequestException:
        pass

    end_date = now.date()
    if latest_sched_dt is None:
        oldest = end_date - timedelta(days=min(max_days_back, max(recent_scoreboard_days * 2, 30)))
        _scan_scoreboard_days(
            team_id, oldest, end_date, now, event_times, scoreboard_timeout
        )
    else:
        stale_vs_now = (end_date - latest_sched_dt.date()).days
        if stale_vs_now >= 3:
            oldest = end_date - timedelta(days=recent_scoreboard_days)
            _scan_scoreboard_days(
                team_id, oldest, end_date, now, event_times, scoreboard_timeout
            )
    return sorted(event_times.items(), key=lambda kv: kv[1], reverse=True)


def _summary_date(summary):
    raw = summary.get("header", {}).get("competitions", [{}])[0].get("date", "")
    if not raw:
        return "Unknown"
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return raw[:10]


def _womens_summary(summary):
    league = summary.get("header", {}).get("league", {}) or {}
    slug = (league.get("slug") or "").lower()
    return is_womens_espn_competition(league.get("name") or "") or "wwc" in slug or ".w." in f".{slug}."


def _team_players(summary, team_id):
    for roster in summary.get("rosters", []):
        if str(roster.get("team", {}).get("id")) == str(team_id):
            return roster.get("roster", []) or []
    return None


def fetch_latest_espn_roster(country_label, game_id=None, game_index=1, team_id=None, known_roles=None):
    if not team_id or normalize_name(country_label) in ESPN_TEAM_ID_OVERRIDES:
        team_id = lookup_espn_team(country_label)
    known_roles = known_roles or {}
    if not team_id:
        print(f"  {'lineup':<10} ! could not resolve ESPN team ID for {country_label}")
        return None
    if game_id:
        print(f"  {'lineup':<10} using provided gameId {game_id} for {country_label}")
        candidates = [str(game_id)]
    else:
        events = completed_espn_events_for_team(team_id)
        if not events:
            print(f"  {'lineup':<10} ! no completed ESPN matches found for {country_label}")
            return None
        start = max(0, game_index - 1)
        if start >= len(events):
            print(
                f"  {'lineup':<10} ! --game-index {game_index} requested but only {len(events)} "
                "completed match(es) found. Using the oldest available."
            )
            start = len(events) - 1
        candidates = [eid for eid, _dt in events[start:]]
    chosen = None
    for event_id in candidates:
        summary = espn_request_json(
            "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/summary", params={"event": event_id}
        )
        if _womens_summary(summary) and not game_id:
            print(f"  {'lineup':<10} skipped women's match {event_id} ({_summary_date(summary)}) filed under the "
                  f"{country_label} team")
            continue
        chosen = (event_id, summary)
        break
    if chosen is None:
        print(f"  {'lineup':<10} ! no completed men's ESPN match found for {country_label}")
        return None
    event_id, summary = chosen
    date_str = _summary_date(summary)
    players = _team_players(summary, team_id)
    if players is None:
        print(f"  {'lineup':<10} ! ESPN summary for {country_label} did not include a matching roster")
        return None
    if not players:
        print(f"  {'lineup':<10} ! ESPN match {event_id} ({date_str}) lists no {country_label} players; "
              f"every row is set False")
    try:
        stale_days = (datetime.now(timezone.utc).date() - datetime.fromisoformat(date_str).date()).days
    except ValueError:
        stale_days = 0
    if stale_days > 21:
        print(
            f"  {'lineup':<10} ! latest ESPN lineup source looks stale ({date_str}). "
            "Pass --gameid <eventId> if a newer match exists."
        )
    athlete_role_cache = {}
    roster = []
    missing_jersey_count = 0
    for player in players:
        aliases = build_espn_player_aliases(player)
        if not aliases:
            continue
        raw_jersey = player.get("jersey")
        jersey = int(raw_jersey) if raw_jersey and str(raw_jersey).isdigit() else None
        if jersey is None:
            missing_jersey_count += 1
        athlete_id = str(player.get("athlete", {}).get("id") or "")
        role = espn_lineup_role(player.get("position", {}).get("abbreviation"))
        if role is None and athlete_id:
            if athlete_id not in athlete_role_cache:
                athlete_role_cache[athlete_id] = known_roles.get(athlete_id) or fetch_espn_athlete_role(athlete_id)
            role = athlete_role_cache[athlete_id]
        roster.append({"aliases": aliases, "jersey": jersey, "role": role, "athlete_id": athlete_id or None})
    lineup_url = f"https://www.espn.com/soccer/lineups/_/gameId/{event_id}"
    match_name = summary.get("header", {}).get("competitions", [{}])[0].get("name") or f"Match {event_id}"
    if roster and missing_jersey_count == len(roster):
        print(
            f"  {'lineup':<10} ! ESPN roster has no jersey numbers for this match "
            f"({missing_jersey_count} player(s)); recent flags will still update, "
            "but squad numbers will not be seeded. Try --game-index 2 for an older match with numbers."
        )
    return {
        "event_id": str(event_id),
        "team_id": str(team_id),
        "match_name": match_name,
        "date": date_str,
        "season": str((summary.get("header", {}).get("season") or {}).get("year") or
                      (date_str[:4] if date_str[:4].isdigit() else "")),
        "country": country_label,
        "lineup_url": lineup_url,
        "roster": roster,
    }

def espn_seed_entry(latest_match, jersey):
    return {
        "season": latest_match["season"],
        "match_date": latest_match["date"],
        "country": latest_match["country"],
        "number": jersey,
        "source": "espn",
    }

def map_recent_players_to_roster(player_profiles, latest_match):
    recent_flags, recent_numbers, _unmatched = map_recent_players_with_unmatched(player_profiles, latest_match)
    return (recent_flags, recent_numbers)

def map_recent_players_with_unmatched(player_profiles, latest_match):
    if not latest_match:
        return ({}, {}, [])
    country_label = latest_match.get("country", "")
    roster_names = list(player_profiles.items())
    roster_by_key = dict(roster_names)
    recent_flags = {key: False for key in player_profiles.keys()}
    recent_numbers = {}
    unmatched = []
    taken = set()
    event_name_overrides = ESPN_EVENT_PLAYER_NAME_OVERRIDES.get(
        str(latest_match.get("event_id", "")), {}
    )

    def local_match_names(key):
        return player_name_alias_variants(country_label, key) or {key}

    for espn_player in latest_match["roster"]:
        matched_key = None
        aliases = espn_player["aliases"]
        espn_role = espn_player.get("role")
        for alias in aliases:
            override_key = normalize_name(event_name_overrides.get(alias, ""))
            if (
                not override_key
                or override_key not in roster_by_key
                or override_key in taken
                or override_key in EXCLUDE_FROM_ESPN_RECENT
            ):
                continue
            profile = roster_by_key[override_key]
            if espn_skip_mononym_role_mismatch(override_key, profile["roles"], espn_role):
                continue
            if not espn_roster_role_compatible(profile["roles"], espn_role):
                continue
            matched_key = override_key
            break
        candidates = []
        if matched_key is None:
            for key, profile in roster_names:
                if key in taken or key in EXCLUDE_FROM_ESPN_RECENT:
                    continue
                if espn_skip_mononym_role_mismatch(key, profile["roles"], espn_role):
                    continue
                names = local_match_names(key)
                if not any(
                    compatible_name_tokens(nm, alias) for nm in names for alias in aliases
                ):
                    continue
                if not any(espn_local_matches_full_aliases(nm, aliases) for nm in names):
                    continue
                candidates.append(key)
            if candidates:
                matched_key = max(
                    candidates,
                    key=lambda k: (
                        max(espn_local_name_match_score(nm, aliases) for nm in local_match_names(k)),
                        espn_local_name_match_tiebreak(k, aliases),
                        1 if espn_roster_role_compatible(roster_by_key[k]["roles"], espn_role) else 0,
                    ),
                )
        if matched_key is None:
            for key, profile in roster_names:
                if key in taken or key in EXCLUDE_FROM_ESPN_RECENT:
                    continue
                if espn_skip_mononym_role_mismatch(key, profile["roles"], espn_role):
                    continue
                roster_tokens = [tok for tok in key.split() if tok]
                if len(roster_tokens) == 1:
                    if any((roster_tokens[0] == t for alias in espn_player["aliases"] for t in alias.split())):
                        matched_key = key
                        break
        if matched_key is None:
            unmatched.append(espn_player)
            continue
        taken.add(matched_key)
        recent_flags[matched_key] = True
        if espn_player.get("jersey") is None:
            continue
        recent_numbers[matched_key] = espn_seed_entry(latest_match, espn_player["jersey"])
    for key in EXCLUDE_FROM_ESPN_RECENT:
        if recent_flags.get(key):
            recent_flags[key] = False
            recent_numbers.pop(key, None)
    return (recent_flags, recent_numbers, unmatched)

def season_matches_year(season_text, year):
    if not season_text:
        return False
    nums = re.findall(r"\d{2,4}", season_text)
    if not nums:
        return False
    target_short = year % 100
    for raw in nums:
        val = int(raw)
        if len(raw) == 4 and val == year:
            return True
        if len(raw) == 2 and val == target_short:
            return True
    return False
