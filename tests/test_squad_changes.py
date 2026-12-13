import unittest

from scripts.print_squad_changes import squad_changes

BEFORE = ["Starters:", "  SLOT  PLAYER  POS  RATING  NO.", "  CF    Nine    CF    96.10  #9", "  GK    Keeper  GK    72.00  #1"]
WIDER = ["Starters:", "  SLOT  PLAYER      POS  RATING  NO.", "  CF    Nine        CF    96.10  #9",
         "  GK    Keeper      GK    72.00  #1"]


class SquadChangesTest(unittest.TestCase):
    def test_wider_columns_are_not_a_change(self):
        self.assertEqual(squad_changes(BEFORE, WIDER), [])

    def test_only_the_changed_row_is_reported(self):
        for row in ("  GK    Goalkeeper  GK    72.00  #1", "  GK    Keeper      GK    73.00  #1",
                    "  GK    Keeper      GK    72.00  #12"):
            with self.subTest(row=row):
                self.assertEqual(squad_changes(BEFORE, WIDER[:-1] + [row]), [([BEFORE[-1]], [row])])


if __name__ == "__main__":
    unittest.main()
