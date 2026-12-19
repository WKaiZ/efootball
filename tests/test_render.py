import unittest

from common import squadfile
from gameplan.compare import worse_slots
from gameplan.render import squad_rows
from gameplan.snapshot import snapshot_from_rows, snapshot_from_squads, snapshot_squads
from tests.support import Roster

EXPECTED_RESERVE = """FIRST SQUAD ═════════════════════════════════════════════════════════════════════

  STARTERS                               │  SUBSTITUTES
  SLOT  PLAYER         POS  RATING  NO.  │  SLOT  PLAYER         POS  RATING  NO.
  CF    Nine           CF    96.10  #9   │  CF    Second Nine    CF    70.00  #19
  LWF   Left Wing      LWF   74.00  #11  │  LWF   Shadow         SS    69.00  #17
  RWF   Right Wing     RWF   73.50  #7   │  RWF   VACANT
  AMF   Playmaker      AMF   80.25  #10  │  AMF   VACANT
  CMF   Box Mid        CMF   72.00  #8   │  CMF   VACANT
  DMF   Anchor         DMF   71.00  #6   │  DMF   VACANT
  LB    Left Back      LB    70.00  #3   │  LB    VACANT
  CB    Stopper        CB    75.00  #4   │  CB    Third Back     CB    69.00  #15
  CB    Sweeper        CB    74.00  #5   │  CB    VACANT
  RB    Right Back     RB    70.50  #2   │  RB    VACANT
  GK    Keeper         GK    72.00  #1   │  GK    Second Keeper  GK    65.00  #12

  WILDCARD
  WILD  VACANT
"""

VACANT_SQUAD = """SECOND SQUAD ════════════════════════════════════════════════════════════════════

  STARTERS                               │  SUBSTITUTES
  SLOT  PLAYER         POS  RATING  NO.  │  SLOT  PLAYER         POS  RATING  NO.
{slots}

  WILDCARD
  WILD  VACANT
""".format(slots="\n".join(f"  {slot:<6}VACANT{' ' * 25}  │  {slot:<6}VACANT" for slot in (
    "CF", "LWF", "RWF", "AMF", "CMF", "DMF", "LB", "CB", "CB", "RB", "GK")))

EXPECTED_BACKUP = f"{EXPECTED_RESERVE}\n\n{VACANT_SQUAD}"


def fixture_roster():
    roster = Roster()
    roster.card("p9", "CF", 96.10, "Epic", numbers=[9], name="Nine")
    roster.card("p11", "LWF", 74.0, numbers=[11], name="Left Wing")
    roster.card("p7", "RWF", 73.5, numbers=[7], name="Right Wing")
    roster.card("p10", "AMF", 80.25, numbers=[10], name="Playmaker")
    roster.card("p8", "CMF", 72.0, numbers=[8], name="Box Mid")
    roster.card("p6", "DMF", 71.0, numbers=[6], name="Anchor")
    roster.card("p3", "LB", 70.0, numbers=[3], name="Left Back")
    roster.card("p5", "CB", 74.0, numbers=[5], name="Sweeper")
    roster.card("p4", "CB", 75.0, numbers=[4], name="Stopper")
    roster.card("p2", "RB", 70.5, numbers=[2], name="Right Back")
    roster.card("p1", "GK", 72.0, numbers=[1], name="Keeper")
    roster.card("p19", "CF", 70.0, numbers=[19], name="Second Nine")
    roster.card("p17", "SS", 69.0, numbers=[17], name="Shadow")
    roster.card("p15", "CB", 69.0, numbers=[15], name="Third Back")
    roster.card("p12", "GK", 65.0, numbers=[12], name="Second Keeper")
    return roster


def players_rows(roster):
    rows = []
    for pid, pos, rating, recent, card_type, prof, semi in roster.conn.execute(
            "SELECT player_id, position, rating, recent, card_type, proficient_positions, "
            "semiproficient_positions FROM game_data"):
        rows.append({"name": roster.names[pid], "position": pos, "rating": rating, "recent": bool(recent),
                     "card_type": card_type, "proficient_positions": prof, "semiproficient_positions": semi})
    return rows


def saved(roster, group):
    return squadfile.parse(squadfile.dump(squad_rows(roster.draft(group))))


class RenderFixtureTest(unittest.TestCase):
    def test_backup_renders_two_squads(self):
        self.assertEqual(fixture_roster().render("backup"), EXPECTED_BACKUP)

    def test_reserve_renders_one_full_squad(self):
        self.assertEqual(fixture_roster().render("reserve"), EXPECTED_RESERVE)

    def test_a_line_that_cannot_be_read_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "cannot read"):
            squadfile.parse("FIRST SQUAD\n  CF    Nine  │  CF    VACANT\n")

    def test_names_with_wide_and_combined_letters_stay_aligned(self):
        rows = saved(fixture_roster(), "reserve")
        rows[0] = {**rows[0], "player": "Şamämmet Hydy\u0301row"}
        lines = squadfile.dump(rows).splitlines()
        self.assertEqual(len({squadfile.display_width(line.split("│")[0]) for line in lines if "│" in line}), 1)
        self.assertEqual(squadfile.parse("\n".join(lines)), rows)

    def test_unchanged_roster_redrafts_to_no_worse_slots(self):
        roster = fixture_roster()
        before = snapshot_from_rows(saved(roster, "backup"), players_rows(roster), country="testland", group="backup")
        after = snapshot_from_squads("testland", "backup", roster.draft("backup"))
        self.assertEqual(worse_slots(before, after), [])
        self.assertEqual(squadfile.dump(squad_rows(snapshot_squads(after))), EXPECTED_BACKUP)

    def test_every_group_is_saved_and_read_back_unchanged(self):
        roster = fixture_roster()
        names = ["First", "Second", "Third", "Fourth"]
        for group, count in (("contender", 4), ("challenger", 3), ("backup", 2), ("reserve", 1)):
            with self.subTest(group=group):
                rows = saved(roster, group)
                self.assertEqual(rows, squad_rows(roster.draft(group)))
                snapshot = snapshot_from_rows(rows, players_rows(roster), country="testland")
                self.assertEqual([squad["name"] for squad in snapshot["squads"]], names[:count])
                self.assertEqual(snapshot["group"], group)
                self.assertEqual(squadfile.dump(squad_rows(snapshot_squads(snapshot))), roster.render(group))

    def test_removed_player_shows_up_as_worse_slot(self):
        roster = fixture_roster()
        before = snapshot_from_rows(saved(roster, "backup"), players_rows(roster), country="testland", group="backup")
        roster.conn.execute("DELETE FROM game_data WHERE player_id = 'p4'")
        after = snapshot_from_squads("testland", "backup", roster.draft("backup"))
        worse = [(w["section"], w["slot"], w["before"]["name"], w["reason"]) for w in worse_slots(before, after)]
        self.assertIn(("starters", "CB", "Sweeper", "same rank 2, rating 74.00 -> 69.00"), worse)


if __name__ == "__main__":
    unittest.main()
