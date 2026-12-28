import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import efootball_build


class NationBuildTests(unittest.TestCase):
    def cards_left(self, prune):
        saved = {"id": "1", "type": "Epic", "rating": "98.68", "status": "confirmed", "asof": "2026-09-03"}
        mine = efootball_build.card_key("brazil", "Adriano", "CF", "Epic", 98.68)
        other = efootball_build.card_key("france", "Thierry Henry", "CF", "Epic", 100.03)
        cache = {"cards": {mine: dict(saved), other: dict(saved)}, "miss": {}}
        wants = [("brazil", "Adriano", "CF", "Epic", 98.68, "2026-09-03", 1, None)]
        with mock.patch.object(efootball_build, "save_card_cache"), mock.patch.object(efootball_build, "log"), \
                mock.patch.object(efootball_build.cardfetch, "resolve", side_effect=AssertionError("looked up again")):
            efootball_build._backfill_cards(wants, cache, date(2026, 12, 28), prune=prune)
        return mine in cache["cards"], other in cache["cards"]

    def test_a_single_nation_keeps_the_cards_of_the_others(self):
        self.assertEqual(self.cards_left(prune=False), (True, True))

    def test_a_full_build_drops_cards_no_row_has(self):
        self.assertEqual(self.cards_left(prune=True), (True, False))


if __name__ == "__main__":
    unittest.main()
