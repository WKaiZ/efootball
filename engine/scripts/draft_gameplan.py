import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import nations, squadfile
from common.files import write_atomic
from common.paths import DB_PATH
from gameplan.data import load_roles
from gameplan.render import squad_rows
from gameplan.squads import draft_squads


def main():
    country = nations.slug(sys.argv[1] if len(sys.argv) > 1 else "belgium")
    out_path, group = nations.squad_path(country), nations.group_of(country)
    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        roles_by_pos = load_roles(conn, country)
        if not roles_by_pos:
            print(f"No game_data rows found for country '{country}'; every position will be VACANT.", file=sys.stderr)
        saved = squadfile.tactics(out_path.read_text(encoding="utf-8")) if out_path.is_file() else {}
        text = squadfile.dump(squad_rows(draft_squads(conn, roles_by_pos, group)), saved)
    finally:
        conn.close()
    print(f"  {'squad':<10} {out_path.relative_to(nations.REPO)}")
    print("\n".join(f"  {line}" if line else line for line in text.splitlines()))
    write_atomic(out_path, text)


if __name__ == "__main__":
    from common import runlock
    runlock.hold()
    main()
