import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import prune_moved_highlights as moved
import reserve
from card_release import Unknown, shift
from common import nations, playerfile, runlock
from common.files import read_optional_json, write_atomic

WINDOWS_PATH = ROOT / "data" / "transfer_windows.json"
LEAGUES = {"ENG": "Premier League", "ESP": "LaLiga", "GER": "Bundesliga", "ITA": "Serie A", "FRA": "Ligue 1"}
NO_ANSWER = "did not answer"


def update_windows(saved, today, fetch=moved.fetch_windows, out=print):
    windows = {code: saved.get(code) or [] for code in LEAGUES}
    for code, league in LEAGUES.items():
        if any(end > today for _start, end in windows[code]):
            continue
        try:
            found = sorted(fetch(code).values())
        except Unknown as exc:
            out(f"- ! {league}: {exc}")
            continue
        upcoming = [window for window in found if window[1] > today]
        if upcoming:
            windows[code] = [window for window in windows[code] if window[1] == today] + upcoming
            out(f"- {league}: " + ", ".join(f"{start} to {end}" for start, end in upcoming))
        else:
            out(f"- {league}: next window not published yet")
    return windows


def periods(windows):
    merged = []
    for start, end in sorted(window for found in windows.values() for window in found):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def current_period(windows, today):
    return next((period for period in periods(windows) if period[0] <= today <= shift(period[1], 1)), None)


def affected_nations(today, out=print):
    affected, failed, silent = [], [], 0
    for country in nations.select(()):
        if not any(row["card_type"] == "Highlight" for row in playerfile.read(nations.players_path(country))):
            continue
        groups = moved.prune_country(country, dry_run=True, today=today, out=lambda _line: None)
        for row, why in groups["remove"]:
            out(f"- {country}: {moved.label(row, why)}")
        if groups["remove"]:
            affected.append(country)
        no_answer = any(NO_ANSWER in why for _row, why in groups["unclear"])
        silent = silent + 1 if no_answer else 0
        if no_answer:
            failed.append(country)
        if silent == 3:
            out("- ! stopped: a source did not answer for three nations in a row")
            break
    if failed:
        out(f"- ! not fully checked: {', '.join(failed)}")
    return affected, bool(failed)


def prune_reserve(today, dry_run=False, out=print):
    results, unknown = reserve.check_highlights(today)
    gone = [(row, why) for row, verdict, why in results if verdict == "remove"]
    for row, why in gone:
        out(f"- reserve list: {reserve.card_label(row)}: {why}")
    if unknown:
        out(f"- ? reserve list: {len(unknown)} card(s) not matched to a Transfermarkt player yet, not checked: "
            + ", ".join(row["name"] for row in unknown))
    failed = any(NO_ANSWER in why for _row, _verdict, why in results)
    if failed:
        out("- ! reserve list not fully checked: a source did not answer")
    if gone and not dry_run:
        reserve.take_out([row for row, _why in gone])
    return len(gone), failed


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find moved Highlight cards while a top-five league transfer window is open.")
    parser.add_argument("--today", type=lambda text: date.fromisoformat(text).isoformat(), default=date.today().isoformat())
    parser.add_argument("--windows-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="keep the reserve list as it is")
    args = parser.parse_args(argv)
    saved = read_optional_json(WINDOWS_PATH)
    period = current_period(saved, args.today)
    windows = update_windows(saved, args.today)
    if windows != saved:
        write_atomic(WINDOWS_PATH, json.dumps(windows, indent=1) + "\n")
    period = current_period(windows, args.today) or period
    affected, failed, gone = [], False, 0
    if period is None:
        following = next((start for start, _end in periods(windows) if start > args.today), None)
        print(f"No transfer window is open. Next one: {following or 'not published yet'}.")
    else:
        print(f"Transfer window {period[0]} to {period[1]}.")
        if not args.windows_only:
            affected, failed = affected_nations(args.today)
            print(f"Nations with moved Highlight cards: {', '.join(affected) or 'none'}.")
            gone, reserve_failed = prune_reserve(args.today, args.dry_run)
            failed = failed or reserve_failed
            print(f"Reserve list: {gone} moved Highlight card(s) {'found' if args.dry_run else 'removed'}.")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"nations={' '.join(affected)}\nfailed={'true' if failed else ''}\nreserve={gone or ''}\n")


if __name__ == "__main__":
    runlock.hold()
    main()
