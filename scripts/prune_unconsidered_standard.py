import argparse
import math
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import nations, playerfile
from common.files import read_bytes, restore
from common.paths import DB_PATH
from gameplan.constants import is_standard
from gameplan.data import load_roles
from gameplan.squads import draft_squads
from scripts.fetch_game_data import load_country, load_player_id_map, resolve_row_id


def _input_standard_cards(conn, rows, country):
    name_map, ambiguous_names = load_player_id_map(conn)
    cards_by_key = {}
    for row in rows:
        if row["card_type"] != "Standard":
            continue
        player_id = resolve_row_id(conn, country, row, name_map, ambiguous_names, row["line"])
        cards_by_key.setdefault((player_id, row["position"]), []).append(row)
    return cards_by_key


def _considered_cards(conn, roles_by_pos, group):
    considered = set()

    def collect(role, _slot, _stage):
        if is_standard(role):
            considered.add((str(role.player_id), role.position))

    draft_squads(conn, roles_by_pos, group, candidate_observer=collect)
    return considered


def prune_country(country_arg, dry_run=False):
    country = nations.slug(country_arg)
    group = nations.group_of(country)
    players_path = nations.players_path(country)
    rows = playerfile.read(players_path)
    original_content = read_bytes(players_path)
    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        file_cards = _input_standard_cards(conn, rows, country)
        roles_by_pos = load_roles(conn, country)
        baseline_considered = _considered_cards(conn, roles_by_pos, group)
        standard_roles = [
            role
            for roles in roles_by_pos.values()
            for role in roles
            if is_standard(role)
            and not (group == "contender" and role.recent)
            and (str(role.player_id), role.position) in file_cards
        ]

        candidates_to_probe = {}
        for role in standard_roles:
            key = (str(role.player_id), role.position)
            if key not in baseline_considered:
                candidates_to_probe.setdefault(key, role)

        remove_keys = set()
        removed_labels = []
        for key, baseline_role in candidates_to_probe.items():
            source_rows = file_cards.get(key, [])
            if not source_rows:
                continue
            if group == "contender" and any(row["recent"] for row in source_rows):
                continue

            probe_roles = load_roles(conn, country)
            probe_role = next(
                (
                    role
                    for role in probe_roles.get(baseline_role.position, [])
                    if str(role.player_id) == key[0]
                    and role.position == baseline_role.position
                    and is_standard(role)
                ),
                None,
            )
            if probe_role is None:
                continue

            original_rating = probe_role.rating
            if not math.isfinite(original_rating):
                raise ValueError(
                    f"Non-finite rating for {probe_role.name} ({probe_role.position}); "
                    "refusing to prune from an invalid probe."
                )
            probe_rating = float(math.floor(original_rating) + 0.99)
            probe_role.rating = probe_rating
            probe_considered = _considered_cards(conn, probe_roles, group)
            if key not in probe_considered:
                remove_keys.add(key)
                removed_labels.append(f"{baseline_role.name} ({baseline_role.position} {original_rating:.2f})")

        if not remove_keys:
            print(f"  {'prune':<10} no Standard cards removed")
            return 0

        lines_to_remove = {
            row["line"]
            for key in remove_keys
            for row in file_cards.get(key, [])
        }
        verb = "would remove" if dry_run else "removed"
        print(f"  {'prune':<10} {verb} {len(lines_to_remove)} Standard row(s)")
        for label in removed_labels:
            print(f"  {'':<10} - {label}")
        if dry_run:
            return len(lines_to_remove)

        playerfile.write(players_path, [row for row in rows if row["line"] not in lines_to_remove])
        try:
            conn.commit()
            load_country(country)
        except BaseException:
            restore(players_path, original_content)
            raise
        return len(lines_to_remove)
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("country", help="nation slug, e.g. france")
    parser.add_argument("--dry-run", action="store_true", help="report rows without removing them")
    args = parser.parse_args()
    try:
        prune_country(args.country, dry_run=args.dry_run)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f"Selection cleanup failed; no roster rows were intentionally removed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    from common import runlock
    runlock.hold()
    main()
