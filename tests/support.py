import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from common.db import create_tables
from gameplan.data import load_roles
from gameplan.render import render_squads
from gameplan.squads import draft_squads

COUNTRY = "testland"


class Roster:
    def __init__(self, country=COUNTRY):
        self.country = country
        self.conn = sqlite3.connect(":memory:")
        create_tables(self.conn)
        self.names = {}

    def player(self, pid, name=None, numbers=()):
        name = name or pid
        self.names[pid] = name
        self.conn.execute("INSERT OR REPLACE INTO players (player_id, name) VALUES (?, ?)", (pid, name))
        self.conn.execute("DELETE FROM jersey WHERE player_id = ?", (pid,))
        self.conn.executemany(
            "INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, ?, NULL, 'Testland', ?)",
            [(pid, idx, number) for idx, number in enumerate(numbers)],
        )
        return self

    def card(self, pid, position, rating, card_type="Standard", recent=False, prof=(), semi=(), numbers=None,
             name=None):
        if pid not in self.names or numbers is not None:
            self.player(pid, name=name, numbers=numbers or ())
        self.conn.execute(
            "INSERT OR REPLACE INTO game_data (country, player_id, position, rating, recent, card_type, "
            "proficient_positions, semiproficient_positions) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (self.country, pid, position, rating, int(recent), card_type, ",".join(prof), ",".join(semi)),
        )
        return self

    def roles(self):
        return load_roles(self.conn, self.country)

    def draft(self, group="backup", observer=None):
        return draft_squads(self.conn, self.roles(), group, candidate_observer=observer)

    def render(self, group="backup"):
        return render_squads(self.draft(group), group)


def filler(roster, skip=(), start=60, number_base=60, rating=70.0):
    slots = ["CF", "LWF", "RWF", "AMF", "CMF", "DMF", "LB", "RB", "GK"]
    n = 0
    for slot in slots:
        if slot in skip:
            continue
        for k in range(2):
            pid = f"{slot.lower()}{k}"
            roster.card(pid, slot, rating - k, numbers=[number_base + n], name=f"{slot.title()} {k}")
            n += 1
    return roster


def slot_map(section):
    out = {}
    for a in section:
        if a is not None:
            out.setdefault(a.slot, []).append(a)
    return out


def names_at(section, slot):
    return [a.player.name for a in section if a is not None and a.slot == slot]


def vacant_slots(formation, section):
    return [slot for slot, a in zip(formation, section) if a is None]


def temp_dir():
    return tempfile.mkdtemp(prefix="efootball-test-")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
