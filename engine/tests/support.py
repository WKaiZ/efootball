import sqlite3
import weakref

from common.db import create_game_data_table, create_player_tables
from gameplan.data import load_roles
from common import squadfile
from gameplan.models import Assignment, PlayerRole
from gameplan.render import squad_rows
from gameplan.squads import draft_squads

COUNTRY = "testland"


def create_tables(conn):
    create_player_tables(conn)
    create_game_data_table(conn)


class Roster:
    def __init__(self, country=COUNTRY):
        self.country = country
        self.conn = sqlite3.connect(":memory:")
        weakref.finalize(self, self.conn.close)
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
        return squadfile.dump(squad_rows(self.draft(group)))


def filler(roster, skip=(), number_base=60, rating=70.0):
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


def names_at(section, slot):
    return [a.player.name for a in section if a is not None and a.slot == slot]


def vacant_slots(formation, section):
    return [slot for slot, a in zip(formation, section) if a is None]


def assignment_from_occupant(slot, occ):
    if occ is None:
        return None
    role = PlayerRole(
        player_id=occ["player_id"], name=occ["name"], position=occ["position"],
        rating=occ["rating"], recent=occ["recent"], card_type=occ["card_type"],
        proficient_positions=set(occ["proficient_positions"]),
        semiproficient_positions=set(occ["semiproficient_positions"]),
    )
    return Assignment(slot=slot, player=role, jersey=occ["jersey"])


def snapshot_squads(sim):
    squads = []
    for sq in sim["squads"]:
        st = [assignment_from_occupant(s["slot"], s["occupant"]) for s in sq["starters"]]
        if sq["substitutes"] is None:
            sb = [None] * len(st)
        else:
            sb = [assignment_from_occupant(s["slot"], s["occupant"]) for s in sq["substitutes"]]
        wc = [assignment_from_occupant("WILD", o) for o in (sq["wildcards"] or [])]
        squads.append((sq["formation"], st, sb, wc))
    return squads
