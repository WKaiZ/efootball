import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import cardfetch
import efhub
import standard_numbers
from common import runlock
from standard.cards import show_fetch
from standard.data import load_pending
from standard.search import Search
from standard.sync import ACTIONS, prepare_renames, relink_text, sync_existing
from standard.write import row_text, write_changes


SUMMARY_WIDTH = 220


def _brief_reason(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= SUMMARY_WIDTH else text[:SUMMARY_WIDTH - 3] + "..."


def unresolved_lines(country, plan, cards):
    items = [f"row {a['name']} ({a['pos']} {a['rating']:.2f}): {_brief_reason(a.get('reason'))}" for a in plan if a["action"] == "unresolved"]
    items += [f"card {c['name']} ({c['pos']} OVR {c['ovr']}) #{c['id']}: {_brief_reason(why)}" for c, why in cards]
    if not items:
        return [f"  {'unresolved':<10} none for {country}"]
    return [f"  {'unresolved':<10} {len(items)} not resolved for {country}:"] + [f"  {'':<10} - {i}" for i in items]


def format_planned(p):
    nums = "/".join(str(n) for n in p["numbers"])
    return [f"  {'planned':<10} + {row_text(p)} ({p['outcome']})",
            f"  {'':<10}   card #{p['card_id']} TM {p['tm_id']} '{p['tm_name']}' numbers {nums}; "
            f"for {p['target']}; lands {p['where']}"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sync and auto-fill Standard rows.")
    parser.add_argument("country")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    cardfetch.PROGRESS = show_fetch
    efhub.PROGRESS = show_fetch
    standard_numbers.PROGRESS = show_fetch
    country = os.path.basename(os.path.normpath(args.country.strip()))
    stats = standard_numbers.STATS
    pesdb0, efhub0 = len(cardfetch.REQUEST_LOG), len(efhub.REQUEST_LOG)
    tm_keys = ("tm_id_searches", "tm_quick_searches", "tm_club_fetches", "tm_scrapes", "tm_history_fetches",
               "tm_club_searches", "tm_squad_pages", "tm_roster_pages", "tm_api", "espn_searches")
    tm0 = {k: stats[k] for k in tm_keys}
    plan = sync_existing(country, dry_run=args.dry_run, out=print, verbose=args.verbose)
    try:
        prepare_renames(country, plan)
    except standard_numbers.Blocked as exc:
        print(f"  {'standard':<10} ! Transfermarkt stopped ({exc}); renames left out")
        for a in plan:
            if a.pop("rename", None):
                a.update(action="unresolved", reason=f"rename not prepared: {exc}")
    for note in standard_numbers.LEARNED:
        print(f"  {'clubs':<10} {note}")
    counts = ", ".join(f"{sum(a['action'] == k for a in plan)} {k}" for k in ACTIONS)
    counts += f", {sum(a.get('new_prof') is not None for a in plan)} positions"
    verb = "would sync" if args.dry_run else "syncing"
    print(f"  {'standard':<10} {verb} {len(plan)} Standard row(s): {counts}")
    pending_before = load_pending()
    learned0 = len(standard_numbers.LEARNED)
    result = Search(country, plan, dry_run=args.dry_run, verbose=args.verbose).run()
    if args.verbose:
        for p in result["planned"]:
            print("\n".join(format_planned(p)))
    for a in result.get("relinked", []):
        print(f"  {'planned':<10} ~ {relink_text(a)}")
    for note in standard_numbers.LEARNED[learned0:]:
        print(f"  {'clubs':<10} {note}")
    print(f"  {'search':<10} {len(result['worse'])} worse slot(s), {len(result['planned'])} planned row(s), "
          f"{len(result['pending'])} target(s) pending")
    for line in unresolved_lines(country, plan, result.get("unresolved", [])):
        print(line)
    pesdb, efh = len(cardfetch.REQUEST_LOG) - pesdb0, len(efhub.REQUEST_LOG) - efhub0
    tm = {k: stats[k] - tm0[k] for k in tm_keys}
    if args.verbose or pesdb + efh + sum(tm.values()):
        tm_total = sum(tm.values()) - tm["espn_searches"] - tm["tm_api"]
        print(f"  {'requests':<10} pesdb {pesdb}, efHUB {efh}, Transfermarkt {tm_total} "
              f"({tm['tm_id_searches']} id web searches, {tm['tm_quick_searches']} quick searches, "
              f"{tm['tm_club_fetches']} club pages, {tm['tm_scrapes']} scrapes, "
              f"{tm['tm_history_fetches']} transfer-history requests, {tm['tm_club_searches']} club searches, "
              f"{tm['tm_squad_pages']} squad pages, {tm['tm_roster_pages']} national squad pages; plus "
              f"{tm['tm_api']} JSON API calls), ESPN searches {tm['espn_searches']}")
    if args.dry_run:
        return plan, result
    code = write_changes(country, plan, result["planned"], pending_before, verbose=args.verbose)
    if code:
        raise SystemExit(code)
    return plan, result


if __name__ == "__main__":
    runlock.hold()
    main()
