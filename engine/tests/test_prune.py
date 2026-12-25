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

    def test_each_extra_squad_keeps_more_cards(self):
        kept = {}
        for group in ("reserve", "backup", "challenger", "contender"):
            roster = Roster()
            number = 0
            for slot in ("CF", "LWF", "RWF", "AMF", "CMF", "DMF", "LB", "CB", "CB", "RB", "GK"):
                for rating in (80.0, 75.0, 70.0, 65.0, 60.0, 55.0, 50.0):
                    number += 1
                    roster.card(f"p{number}", slot, rating, numbers=[number])
            kept[group] = {pid for pid, _position in _considered_cards(roster.conn, roster.roles(), group)}
        self.assertLess(kept["reserve"], kept["backup"])
        self.assertLess(kept["backup"], kept["challenger"])
        self.assertLess(kept["challenger"], kept["contender"])


if __name__ == "__main__":
    unittest.main()
