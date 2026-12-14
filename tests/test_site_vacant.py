import unittest

from scripts.efootball_build import _parse_vacant

TEXT = """First Squad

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

Third Squad

Starters:
  SLOT  PLAYER   POS  RATING  NO.
  CF    Ten      CF    70.00  #10
"""


class VacantStartersTest(unittest.TestCase):
    def test_each_squad_lists_its_own_empty_starting_places(self):
        self.assertEqual(_parse_vacant(TEXT), {"first": ["LWF"], "second": ["CF", "CB", "CB"]})

    def test_a_file_with_one_squad_counts_as_the_first(self):
        self.assertEqual(_parse_vacant("Starters:\n  GK    VACANT\n"), {"first": ["GK"]})


if __name__ == "__main__":
    unittest.main()
