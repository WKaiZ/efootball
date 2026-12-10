import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common.country_locator import resolve_country_dir
from gameplan.compare import format_worse, worse_slots
from gameplan.data import load_roles
from gameplan.snapshot import parse_squad_text, snapshot_from_squads
from gameplan.squads import draft_squads
from scripts.fetch_game_data import parse_line, resolve_players_file


def country_group(country):
    folder = resolve_country_dir(country)
    return os.path.basename(os.path.dirname(os.path.abspath(folder)))


def country_name(country):
    return os.path.basename(os.path.normpath(country.strip()))


def simulate(conn, country, roles_by_pos=None, group=None):
    name = country_name(country)
    if group is None:
        group = country_group(country)
    if roles_by_pos is None:
        roles_by_pos = load_roles(conn, name)
    return snapshot_from_squads(name, group, draft_squads(conn, roles_by_pos, group))


def load_players_rows(country):
    rows = []
    with open(resolve_players_file(country), encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            ok, data = parse_line(stripped, n)
            if not ok:
                raise ValueError(data["error"])
            rows.append(data)
    return rows


def read_squad_file(country, group, strict=True):
    name = country_name(country)
    with open(os.path.join(resolve_country_dir(country), f"{name}.txt"), encoding="utf-8") as fh:
        text = fh.read()
    return parse_squad_text(text, load_players_rows(country), country=name, group=group, strict=strict)


def check_country(conn, country):
    sim = simulate(conn, country)
    before = read_squad_file(country, sim["group"])
    return worse_slots(before, sim), before, sim


if __name__ == "__main__":
    import sqlite3
    from contextlib import closing
    from gameplan.constants import DB_PATH

    db = os.environ.get("SQUAD_SIM_DB", DB_PATH)
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as connection:
        for arg in sys.argv[1:]:
            found, _b, _s = check_country(connection, arg)
            print(f"{arg}: {len(found)} slot(s) got worse")
            for line in format_worse(found):
                print(f"  {line}")
