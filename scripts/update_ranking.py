#!/usr/bin/env python3
"""Sync nation groups from FIFA's latest official men's ranking."""

import json
import os
import re
import sys
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RANKING_PATH = ROOT / "nations" / "ranking.json"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ranking.yml"
RANKING_PAGE = "https://inside.fifa.com/fifa-rankings/world-ranking/men"
FIFA_API = "https://api.fifa.com/api/v3"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
)

# FIFA's English labels for these teams differ from the labels used in this repo.
TEAM_NAME_ALIASES = {
    "United States": "USA",
    "Iran": "IR Iran",
    "South Korea": "Korea Republic",
    "DR Congo": "Congo DR",
    "Ireland": "Republic of Ireland",
    "Bosnia & Herzegovina": "Bosnia and Herzegovina",
    "Cape Verde": "Cabo Verde",
    "China": "China PR",
    "Kyrgyzstan": "Kyrgyz Republic",
    "Trinidad & Tobago": "Trinidad And Tobago",
    "Gambia": "The Gambia",
    "North Korea": "DPR Korea",
    "Republic of the Congo": "Congo",
    "St. Kitts & Nevis": "St. Kitts and Nevis",
    "Antigua & Barbuda": "Antigua And Barbuda",
    "Macao": "Macau, China",
    "São Tomé & Príncipe": "São Tomé and Príncipe",
    "Turks & Caicos Islands": "Turks And Caicos Islands",
    "Hong Kong, China": "Hong Kong",
    "St Vincent and the Grenadines": "St. Vincent / Grenadines",
    "Brunei Darussalam": "Brunei",
}


def normalize_name(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", value.lower())


def request_json(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Origin": "https://inside.fifa.com",
            "Referer": RANKING_PAGE,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def request_page():
    request = urllib.request.Request(
        RANKING_PAGE,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def latest_schedule():
    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        request_page(),
        re.DOTALL,
    )
    if not match:
        raise RuntimeError("Could not find FIFA ranking page data")
    page = json.loads(match.group(1))
    ranking = page["props"]["pageProps"]["pageData"]["ranking"]
    schedules = ranking["allAvailableDates"]
    if not schedules:
        raise RuntimeError("FIFA ranking page has no published schedule dates")
    latest = max(schedules, key=lambda item: item["date"])
    schedule_id = latest.get("id")
    ranking_date = latest.get("date")
    date.fromisoformat(ranking_date)
    if not schedule_id:
        raise RuntimeError("Latest FIFA ranking has no schedule identifier")
    next_update = ranking.get("nextUpdateDate")
    if not next_update:
        raise RuntimeError("FIFA ranking page has no next update date")
    next_update = datetime.fromisoformat(next_update.replace("Z", "+00:00"))
    if next_update.tzinfo is None:
        next_update = next_update.replace(tzinfo=timezone.utc)
    return ranking_date, schedule_id, next_update.astimezone(timezone.utc)


def next_check_time(next_update):
    # Run at FIFA's announced time. If the release is late, retry weekly instead
    # of falling back to daily polling.
    target = next_update
    now = datetime.now(timezone.utc)
    while target <= now:
        target += timedelta(days=7)
    return target


def update_workflow_schedule(run_at):
    cron = f"{run_at.minute} {run_at.hour} {run_at.day} {run_at.month} *"
    content = WORKFLOW_PATH.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'(?m)^([ \t]+- cron: )"[^"]+"$',
        lambda match: f'{match.group(1)}"{cron}"',
        content,
        count=1,
    )
    if count != 1:
        raise RuntimeError(f"Could not update the schedule in {WORKFLOW_PATH}")
    if updated != content:
        WORKFLOW_PATH.write_text(updated, encoding="utf-8")
        return True
    return False


def read_snapshot(schedule_id):
    query = urllib.parse.urlencode(
        {"rankingScheduleId": schedule_id, "count": 250, "language": "en"}
    )
    url = f"{FIFA_API}/fifarankings/rankings/rankingsbyschedule?{query}"
    data = request_json(url)
    results = data.get("Results") or []
    if data.get("ContinuationToken"):
        raise RuntimeError("FIFA ranking is paginated; refusing an incomplete snapshot")
    if len(results) != 211:
        raise RuntimeError(f"Expected 211 FIFA teams, received {len(results)}")
    return results


def group_for_rank(rank):
    if rank <= 20:
        return "contenders"
    if rank <= 50:
        return "challengers"
    if rank <= 100:
        return "backup"
    return "reserve"


def team_label(result):
    names = result.get("TeamName") or []
    for item in names:
        if item.get("Locale") == "en-GB" and item.get("Description"):
            return item["Description"]
    for item in names:
        if item.get("Description"):
            return item["Description"]
    raise RuntimeError(f"FIFA team has no name: {result!r}")


def snapshot_rows(results, old_countries):
    by_name = {normalize_name(item["name"]): item for item in old_countries}
    for source_name, repo_name in TEAM_NAME_ALIASES.items():
        source = normalize_name(source_name)
        target = normalize_name(repo_name)
        if target in by_name:
            by_name[source] = by_name[target]

    rows = []
    for result in results:
        rank = result.get("Rank")
        if not isinstance(rank, int) or rank < 1:
            raise RuntimeError(f"Invalid FIFA rank: {rank!r}")
        source_name = team_label(result)
        old = by_name.get(normalize_name(source_name))
        if old is None:
            raise RuntimeError(f"Unmapped FIFA team name: {source_name}")
        rows.append(
            {
                "rank": rank,
                "id": old["id"],
                "name": old["name"],
                "group": group_for_rank(rank),
            }
        )

    rows.sort(key=lambda item: item["rank"])
    if [item["rank"] for item in rows] != list(range(1, 212)):
        raise RuntimeError("FIFA ranking does not contain the expected ranks 1–211")
    if len({item["id"] for item in rows}) != 211:
        raise RuntimeError("FIFA team names did not map to 211 unique nation ids")
    return rows


def nation_directory(nation_id):
    matches = [
        path
        for path in (ROOT / "nations").glob(f"*/{nation_id}")
        if path.is_dir()
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"Expected one nation folder for {nation_id}, found {len(matches)}"
        )
    return matches[0]


def write_ranking(data):
    fd, temp_name = tempfile.mkstemp(dir=RANKING_PATH.parent, prefix="ranking.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temp_name, RANKING_PATH)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def set_github_output(values):
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as stream:
        for key, value in values.items():
            stream.write(f"{key}={value}\n")


def main():
    current = json.loads(RANKING_PATH.read_text(encoding="utf-8"))
    ranking_date, schedule_id, next_update = latest_schedule()
    run_at = next_check_time(next_update)
    schedule_changed = update_workflow_schedule(run_at)
    if ranking_date <= current["ranking_date"]:
        print(
            f"FIFA ranking is unchanged ({current['ranking_date']}); "
            f"page reports {ranking_date}. Next check: {run_at.isoformat()}"
        )
        set_github_output(
            {
                "updated": "false",
                "schedule_changed": str(schedule_changed).lower(),
                "ranking_date": current["ranking_date"],
                "scheduled_at": run_at.isoformat(),
                "nations": "",
            }
        )
        return

    results = read_snapshot(schedule_id)
    updated_rows = snapshot_rows(results, current["countries"])
    old_by_id = {item["id"]: item for item in current["countries"]}
    changed_nations = []
    moves = []

    # Validate all paths before moving any folder, so a bad checkout cannot be half-moved.
    for item in updated_rows:
        old = old_by_id[item["id"]]
        current_path = nation_directory(item["id"])
        target_path = ROOT / "nations" / item["group"] / item["id"]
        if old["group"] != item["group"] or current_path.parent.name != item["group"]:
            changed_nations.append(item["id"])
        if current_path != target_path:
            if target_path.exists():
                raise RuntimeError(f"Cannot move {item['id']}: destination already exists")
            moves.append((current_path, target_path))

    for source, destination in moves:
        source.rename(destination)

    current["ranking_date"] = ranking_date
    current["countries"] = updated_rows
    write_ranking(current)

    changed = " ".join(dict.fromkeys(changed_nations))
    print(f"Updated FIFA ranking to {ranking_date} ({len(updated_rows)} teams).")
    print(f"Moved {len(moves)} nation folders; workflow nations: {changed or 'none'}")
    print(f"Next check: {run_at.isoformat()}")
    set_github_output(
        {
            "updated": "true",
            "schedule_changed": str(schedule_changed).lower(),
            "ranking_date": ranking_date,
            "scheduled_at": run_at.isoformat(),
            "nations": changed,
        }
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"FIFA ranking update failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
