import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common.country_locator import resolve_country_dir
from gameplan.constants import DB_PATH
from gameplan.data import load_roles
from gameplan.render import render_lines, squad_lines
from gameplan.squads import draft_squads


def country_group_of(out_path):
    country_dir = os.path.dirname(os.path.abspath(out_path))
    return os.path.basename(os.path.dirname(country_dir))


def main():
    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        country_folder = sys.argv[1] if len(sys.argv) > 1 else "belgium"
        country_name = os.path.basename(os.path.normpath(country_folder.strip()))
        out_path = os.path.join(resolve_country_dir(country_folder), f"{country_name}.txt")

        roles_by_pos = load_roles(conn, country_name)
        if not roles_by_pos:
            print(
                f"No game_data rows found for country '{country_name}'; every position will be VACANT.",
                file=sys.stderr,
            )

        group = country_group_of(out_path)
        rendered = render_lines(squad_lines(draft_squads(conn, roles_by_pos, group), group))
        print(f"  {'squad':<10} {os.path.relpath(out_path, ROOT)}")
        print("\n".join(f"  {line}" if line else line for line in rendered))

        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(rendered) + "\n")
    finally:
        conn.close()


if __name__ == "__main__":
    from common import runlock
    runlock.hold()
    main()
