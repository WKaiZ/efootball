import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import nations, playerfile, squadfile
from gameplan.compare import format_worse, worse_slots
from gameplan.data import load_roles
from gameplan.snapshot import snapshot_from_rows, snapshot_from_squads
from gameplan.squads import draft_squads


def simulate(conn, country, roles_by_pos=None, group=None):
    name = nations.slug(country)
    if group is None:
        group = nations.group_of(country)
    if roles_by_pos is None:
        roles_by_pos = load_roles(conn, name)
    return snapshot_from_squads(name, group, draft_squads(conn, roles_by_pos, group))


def read_squad(country, group, strict=True):
    rows = squadfile.parse(nations.squad_path(country).read_text(encoding="utf-8"))
    return snapshot_from_rows(rows, playerfile.read(nations.players_path(country)), country=nations.slug(country),
                              group=group, strict=strict)


def check_country(conn, country):
    sim = simulate(conn, country)
    before = read_squad(country, sim["group"])
    return worse_slots(before, sim), before, sim


if __name__ == "__main__":
    import sqlite3
    from contextlib import closing
    from common.paths import DB_PATH

    db = os.environ.get("SQUAD_SIM_DB", DB_PATH)
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as connection:
        for arg in sys.argv[1:]:
            found, _b, _s = check_country(connection, arg)
            print(f"{arg}: {len(found)} slot(s) got worse")
            for line in format_worse(found):
                print(f"  {line}")
