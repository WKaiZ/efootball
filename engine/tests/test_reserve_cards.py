import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import card_server
import efootball_build as build
import reserve_store

TODAY = date(2026, 12, 19)
CARD = {"id": "11", "name": "Asano Yuya", "pos": "RWF", "ovr": 80, "max": 91, "type": "Highlight"}
OTHER = {**CARD, "id": "22"}
ROW = {"name": "Asano Yuya", "pos": "RWF", "rating": 91.04, "card": "Highlight", "prof": "RWF", "semi": "RMF",
       "recent": False}
KEY = "_reserve|asano yuya|RWF|Highlight|91"
BODY = {"country": "_reserve", "name": "Asano Yuya", "pos": "RWF", "type": "Highlight", "rating": 91.04}


class ReserveCardsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "card_cache.json"
        self.store = {reserve_store.entry_key("Asano Yuya", "RWF", "Highlight", 91.04): {"card": CARD, "pid": "5"}}
        for p in (
            mock.patch.object(reserve_store.cachedb, "get", lambda ns, key: self.store.get(key)),
            mock.patch.object(reserve_store.cachedb, "put", lambda ns, key, value: self.store.__setitem__(key, value)),
            mock.patch.object(card_server, "CARD_CACHE_PATH", self.path),
            mock.patch.object(card_server, "SQUADS", Path(folder.name) / "squads.json"),
            mock.patch.object(card_server, "PLAYERS", Path(folder.name) / "players.json"),
        ):
            p.start()
            self.addCleanup(p.stop)

    def seeded(self, cards=None):
        cache = {"cards": cards or {}, "miss": {KEY: {"n": 1, "t": "2026-12-01"}}}
        build.seed_reserve_cards(build.reserve_pool([ROW]), cache, lambda *card: "2026-12-18", TODAY)
        self.path.write_text(json.dumps(cache), encoding="utf-8")
        return cache["cards"][KEY]

    def saved(self):
        (entry,) = self.store.values()
        return entry

    def test_a_reserve_card_starts_as_likely_with_the_player_behind_it(self):
        card = self.seeded()
        self.assertEqual((card["id"], card["status"], card["asof"], card["rating"]), ("11", "likely", "2026-12-18", "91.04"))
        self.assertEqual(build.reserve_pool([ROW])[0]["tm_id"], "5")

    def test_a_confirmed_card_is_kept(self):
        chosen = {"id": "22", "status": "confirmed", "rating": "91.04"}
        self.assertEqual(self.seeded({KEY: chosen}), chosen)

    def test_confirming_keeps_the_card_and_its_player(self):
        self.seeded()
        self.assertEqual(card_server.confirm(BODY)["id"], "11")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["cards"][KEY]["status"], "confirmed")
        self.assertEqual(self.saved()["pid"], "5")

    def test_another_card_replaces_the_saved_one_and_its_player_is_looked_up_again(self):
        self.seeded()
        card_server.pick({**BODY, "card": OTHER})
        self.assertEqual(self.saved(), {"card": OTHER})
        self.assertEqual(self.seeded(json.loads(self.path.read_text(encoding="utf-8"))["cards"])["id"], "22")

    def test_a_card_already_in_the_efhub_cache_still_gets_its_nation(self):
        cache = {"clubs": {}, "players": {}, "cards": {}, "nations": {}, "released": {}, "past": {}}
        pool = build.reserve_pool([ROW])

        def refresh(players, log, cache, need_nation):
            self.assertEqual((players, need_nation), ([["11"]], {"11"}))
            cache["cards"]["11"], cache["nations"]["11"] = "Hannover 96", "japan"

        with mock.patch.object(build.cachedb, "efhub_all", lambda: {"11": {"club": "Hannover 96"}}), \
                mock.patch.object(build.siteclubs, "refresh_cards", refresh), \
                mock.patch.object(build.siteclubs, "refresh_released", lambda *args: None), \
                mock.patch.object(build.siteclubs, "refresh_past", lambda *args: None):
            build.add_card_clubs({"_reserve": pool}, lambda country, entry, row: "11", cache, TODAY, None)
        self.assertEqual((pool[0]["nation"], pool[0]["clubs"]), ("japan", ["game-hannover-96"]))


if __name__ == "__main__":
    unittest.main()
