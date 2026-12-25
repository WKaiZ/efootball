import unittest

from common import squadfile
from scripts.efootball_build import vacant_starters
from scripts.history_files import pool_rows, squad_rows

OLD_SQUADS = """First Squad

Starters:
  SLOT  PLAYER   POS  RATING  NO.
  CF    Nine     CF    96.10  #9
  LWF   VACANT

Substitutes:
  SLOT  PLAYER   POS  RATING  NO.
  CF    VACANT

Wildcard:
  WILD  VACANT

Second Squad

Starters:
  SLOT  PLAYER   POS  RATING  NO.
  CF    VACANT
  CB    VACANT
  CB    VACANT
  GK    Keeper   GK    72.00  #1
"""


def as_saved(rows):
    return squadfile.dump([{"player": row["name"], "position": row["pos"], **row} for row in rows])


class VacantStartersTest(unittest.TestCase):
    def test_each_squad_lists_its_own_empty_starting_places(self):
        self.assertEqual(vacant_starters(squad_rows(OLD_SQUADS)), {"first": ["LWF"], "second": ["CF", "CB", "CB"]})

    def test_a_file_with_one_squad_counts_as_the_first(self):
        self.assertEqual(vacant_starters(squad_rows("Starters:\n  GK    VACANT\n")), {"first": ["GK"]})


class HistoryFormatsTest(unittest.TestCase):
    def test_old_and_new_squad_files_give_the_same_rows(self):
        rows = squad_rows(OLD_SQUADS)
        self.assertEqual(len(rows), 8)
        self.assertEqual(squad_rows(as_saved(rows)), rows)
        oldest = "Starters:\n  [CF] Nine (CF) rating 96.10 #9\n"
        self.assertEqual(squad_rows(oldest), rows[:1])

    def test_old_and_new_players_files_give_the_same_rows(self):
        new = pool_rows("name, position, rating, recent, card, proficient, semiproficient\n"
                        "Nine, CF, 96.10, true, Highlight, CF SS, LWF\n"
                        "Keeper, GK, 72.00, false, Standard, GK,\n")
        old = pool_rows("Nine, CF, 96.10, True, Highligth, [CF, SS], [LWF]\n"
                        "Keeper, GK, 72.00, Standard, [GK], []x\n")
        self.assertEqual(len(new), 2)
        self.assertEqual(new, old)


if __name__ == "__main__":
    unittest.main()
