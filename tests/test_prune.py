import unittest

from scripts.prune_unconsidered_standard import _considered_cards
from tests.support import Roster


class PruneConsideredCardsTest(unittest.TestCase):
    def considered(self, group):
        roster = Roster()
        for rank, pid in enumerate(("starter", "bench", "wildcard", "spare")):
            roster.card(pid, "GK", 70.0 - 2 * rank, numbers=[rank + 1])
        return {pid for pid, _position in _considered_cards(roster.conn, roster.roles(), group)}

    def test_bench_and_wildcard_cards_are_kept(self):
        for group in ("backup", "reserve"):
            with self.subTest(group=group):
                self.assertLessEqual({"starter", "bench", "wildcard"}, self.considered(group))

    def test_reserve_keeps_the_same_cards_as_backup(self):
        self.assertEqual(self.considered("reserve"), self.considered("backup"))


if __name__ == "__main__":
    unittest.main()
