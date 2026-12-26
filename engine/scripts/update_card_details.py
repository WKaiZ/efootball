import json
import subprocess
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cachedb
import carddetails
import reserve_store
from common import playerfile
from common.nations import PLAYERS_DIR
from efootball_build import RESERVE, card_key, load_card_cache, save_card_cache

SCRIPTS = ROOT / "scripts"


def corrections(countries, cache, log=print):
    known, found = carddetails.builds(cache), defaultdict(list)
    for nation, players in countries.items():
        for player in players:
            for pos, rating, kind, _, _, _, image, _ in player["rows"]:
                entry = cache.get(carddetails.card_in(image))
                if kind != "Highlight" or not carddetails.has_full_details(entry) or entry.get("bulk"):
                    continue
                if carddetails.levels_for(entry, rating, known.get(carddetails.same_card(entry), []), kind) is not None:
                    continue
                new = carddetails.default_rating(entry)
                if entry["pos"] != pos or abs(new - rating) >= carddetails.TRAINING_GAP:
                    log(f"  check {nation}: {player['name']} {pos} {rating:.2f} is linked to a card of {new:.2f} at {entry['pos']}")
                    continue
                found[nation].append((player["name"], pos, rating, new))
    return found


def overwrite(found, card_cache, today, folder=PLAYERS_DIR, log=print):
    changed = []
    for nation, fixes in found.items():
        path = folder / f"{nation}.csv"
        rows = playerfile.read(path)
        for name, pos, old, new in fixes:
            row = next((r for r in rows if r["card_type"] == "Highlight" and abs(r["rating"] - old) < 0.005
                        and (r["name"], r["position"]) == (name, pos)), None)
            if not row:
                continue
            row["rating"] = new
            move_card(card_cache["cards"], nation, name, pos, old, new, today)
            changed.append(nation)
            log(f"  rating {nation}: {name} {pos} {old:.2f} -> {new:.2f}")
        playerfile.write(path, rows, playerfile.RESERVE_COLUMNS if nation == RESERVE else playerfile.COLUMNS)
    return list(dict.fromkeys(changed))


def move_card(cards, nation, name, pos, old, new, today):
    before, after = (card_key(nation, name, pos, "Highlight", rating) for rating in (old, new))
    if before in cards and (before == after or after not in cards):
        cards[after] = {**cards.pop(before), "rating": f"{new:.2f}", "asof": today.isoformat()}
    if nation == RESERVE:
        before, after = (reserve_store.entry_key(name, pos, "Highlight", rating) for rating in (old, new))
        saved = cachedb.get(reserve_store.STORE, before)
        if saved:
            cachedb.put(reserve_store.STORE, after, saved)
            cachedb.delete(reserve_store.STORE, [before])


def run(script, *args):
    subprocess.run([sys.executable, str(SCRIPTS / script), *args], cwd=ROOT, check=True)


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else carddetails.LIMIT
    today, rows = date.today(), carddetails.site_cards()
    cache = carddetails.refresh(rows, today, print, limit)
    with open(Path(carddetails.DOCS_DIR) / "players.json", encoding="utf-8") as f:
        found = corrections(json.load(f)["countries"], cache)
    card_cache = load_card_cache()
    changed = overwrite(found, card_cache, today)
    if not changed:
        carddetails.publish(rows, cache)
        return
    save_card_cache(card_cache)
    cachedb.flush()
    for nation in changed:
        if nation != RESERVE:
            run("fetch_game_data.py", nation)
            run("draft_gameplan.py", nation)
    run("efootball_build.py")


if __name__ == "__main__":
    main()
