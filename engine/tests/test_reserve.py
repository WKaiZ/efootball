import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import cardfetch
import reserve
from common import playerfile
from jersey_fetch.names import normalize_name
from standard import write

LIST = """name, position, rating, card, proficient, semiproficient
Jamie Gittens, LWF, 95.33, Highlight, LWF RWF, LMF
Asano Yuya, RWF, 91.04, Highlight, RWF, RMF
Jamie Gittens, SS, 96.00, Showtime, SS, AMF
"""
GITTENS = {"pid": "670882", "name": "Jamie Gittens", "full_name": "Jamie Jermaine Bynoe-Gittens", "born": "2004-08-08"}


def espn_player(name, athlete_id="7", jersey=20, role="F"):
    return {"aliases": {normalize_name(name)}, "jersey": jersey, "role": role, "athlete_id": athlete_id}


def match(*players):
    return {"event_id": "99", "country": "England", "date": "2026-12-13", "season": "2026", "roster": list(players)}


class ReserveCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "_reserve.csv"
        self.path.write_text(LIST, encoding="utf-8")
        self.cache, self.out = {}, []
        self.born, self.career, self.moved = {"7": "2004-08-08"}, False, "keep"
        self.confirmed = set()
        stack = ExitStack()
        self.addCleanup(stack.close)
        for p in (
            mock.patch.object(reserve, "RESERVE_PATH", self.path),
            mock.patch.object(reserve.cachedb, "get", lambda ns, key: self.cache.get(key)),
            mock.patch.object(reserve.cachedb, "put", lambda ns, key, value: self.cache.__setitem__(key, value)),
            mock.patch.object(reserve, "espn_born", lambda athlete: self.born.get(athlete)),
            mock.patch.object(reserve, "in_national_team", lambda pid, country, event: self.career),
            mock.patch.object(reserve.moved, "check", lambda cards, *a: [(c, self.moved, "left the club") for c in cards]),
            mock.patch.object(reserve.moved, "nation_names", lambda: set()),
            mock.patch.object(reserve, "confirmed_cards", lambda: self.confirmed),
            mock.patch.object(reserve.matching, "name_owner", lambda *a: None),
        ):
            stack.enter_context(p)
        for number, row in enumerate(reserve.load()):
            if row["name"] == "Jamie Gittens":
                card = {"id": str(number), "name": "Jamie Gittens", "pos": row["position"], "ovr": 82, "max": 95,
                        "type": row["card_type"]}
                self.cache[reserve._key(row)] = {**GITTENS, "card": card}

    def call_up(self, *players, nation_rows=(), row_ids=None):
        rows = reserve.load()
        pairs = reserve.candidates(rows, match(*players))
        return asyncio.run(reserve.call_up(None, "england", list(nation_rows), row_ids or {}, rows, pairs, "99",
                                           self.out.append))


class CandidateTest(ReserveCase):
    def keys(self, name):
        return [key for _player, key in reserve.candidates(reserve.load(), match(espn_player(name)))]

    def test_either_name_order_and_the_full_name_are_found(self):
        self.assertEqual(self.keys("Yuya Asano"), ["asano yuya"])
        self.assertEqual(self.keys("Jamie Bynoe-Gittens"), ["jamie gittens"])

    def test_other_players_are_not_candidates(self):
        self.assertEqual(self.keys("Bukayo Saka"), [])

    def test_an_empty_list_has_no_candidates(self):
        self.assertEqual(reserve.candidates([], match(espn_player("Jamie Gittens"))), [])


class SearchTest(unittest.TestCase):
    def test_the_swapped_name_is_searched_before_single_names(self):
        self.assertEqual(reserve.search_terms(["takayoshi shoma"]),
                         ["takayoshi shoma", "shoma takayoshi", "shoma", "takayoshi"])
        self.assertEqual(reserve.search_terms(["diego"]), ["diego"])


class CallUpTest(ReserveCase):
    def test_every_card_of_the_player_joins_the_nation(self):
        result = self.call_up(espn_player("Jamie Gittens"))
        self.assertEqual([(i["pos"], i["type"], i["tm_id"], i["jersey"]) for i in result["items"]],
                         [("LWF", "Highlight", "670882", 20), ("SS", "Showtime", "670882", 20)])
        self.assertEqual(len(result["players"]), 1)
        row = write.new_row(result["items"][0])
        self.assertEqual(playerfile.row_text(row), "Jamie Gittens, LWF, 95.33, true, Highlight, LWF RWF, LMF")

    def test_a_card_not_confirmed_yet_stays_likely(self):
        self.confirmed = {("_reserve|jamie gittens|LWF|Highlight|95", "0")}
        items = self.call_up(espn_player("Jamie Gittens"))["items"]
        self.assertEqual([item["status"] for item in items], ["confirmed", "likely"])
        cache, _stats, _seeded = write.update_card_cache("england", [], items, "", "2026-12-19")
        self.assertEqual([(card["status"], card.get("asof")) for card in cache["cards"].values()],
                         [("confirmed", None), ("likely", "2026-12-19")])

    def test_a_player_with_the_same_name_is_rejected(self):
        self.born = {"7": "2000-11-05"}
        result = self.call_up(espn_player("Jamie Gittens"))
        self.assertEqual((result["items"], result["dropped"], result["players"]), ([], [], []))
        self.assertIn("is not Jamie Gittens", self.out[0])

    def test_the_transfermarkt_national_team_also_confirms_the_player(self):
        self.born, self.career = {}, True
        self.assertEqual(len(self.call_up(espn_player("Jamie Gittens"))["items"]), 2)

    def test_a_highlight_card_is_dropped_when_the_player_left_the_club(self):
        self.moved = "remove"
        result = self.call_up(espn_player("Jamie Gittens"))
        self.assertEqual([i["type"] for i in result["items"]], ["Showtime"])
        self.assertEqual([(row["card_type"], why) for row, why in result["dropped"]], [("Highlight", "left the club")])

    def test_it_replaces_the_standard_card_at_its_position(self):
        rows = playerfile.parse("J. Gittens, LWF, 78.00, true, Standard, LWF,\n"
                                "J. Gittens, CF, 77.00, true, Standard, CF,\n")
        ids = {(normalize_name(row["name"]), row["position"]): "670882" for row in rows}
        result = self.call_up(espn_player("Jamie Gittens"), nation_rows=rows, row_ids=ids)
        self.assertEqual([(i["name"], i["pos"]) for i in result["items"]], [("J. Gittens", "LWF"), ("J. Gittens", "SS")])
        self.assertEqual(result["replaced"], {1})

    def test_a_card_pesdb_does_not_know_stays_in_the_reserve(self):
        with mock.patch.object(cardfetch, "resolve", return_value=(None, 1)) as resolve:
            for _run in range(2):
                self.assertEqual(self.call_up(espn_player("Yuya Asano"))["items"], [])
        self.assertEqual(resolve.call_count, 1)
        self.assertIn("card not found on pesdb", self.out[-1])


class CardPickTest(unittest.TestCase):
    ITEM = {"tm_name": "Jamie Gittens", "pos": "LWF", "type": "Highlight", "rating": 95.33, "card_id": "2", "ovr": 82,
            "max": 95}

    def saved(self, entry):
        key = write.card_key("england", "Jamie Gittens", "LWF", "Highlight", 95.33)
        raw = json.dumps({"cards": {key: entry}, "miss": {}})
        cache, _stats, _seeded = write.update_card_cache("england", [], [self.ITEM], raw, "2026-12-19")
        return cache["cards"][key]["id"]

    def test_a_card_pinned_by_hand_is_not_replaced(self):
        self.assertEqual(self.saved({"id": "1", "type": "Pinned", "rating": "95.33", "status": "confirmed"}), "1")
        self.assertEqual(self.saved({"id": "1", "type": "Highlight", "rating": "95.33", "status": "likely"}), "2")


class PinTest(ReserveCase):
    def identified(self, entry):
        row = next(row for row in reserve.load() if row["name"] == "Asano Yuya")
        self.cache[reserve._key(row)] = {"card": {"id": "1", "name": "Asano Yuya"}, **entry}
        player = {"id": 5, "name": "Yuya Asano", "lifeDates": {"dateOfBirth": "1997-02-17T00:00:00"}}
        pins = self.path.with_name("overrides.json")
        pins.write_text('{"_comment": "", "_reserve": {"Asano Yuya": "5"}}', encoding="utf-8")
        with mock.patch.object(reserve, "OVERRIDES_PATH", pins), \
                mock.patch.object(reserve.tmfetch, "api_by_id", return_value={"5": player}):
            return asyncio.run(reserve.identify(None, row))

    def test_a_pin_replaces_a_failed_or_wrong_lookup_at_once(self):
        for entry in ({"missed": "2999-01-01", "why": "no match"}, {"pid": "4", "name": "Somebody Else"}):
            with self.subTest(entry=entry):
                found = self.identified(entry)
                self.assertEqual((found["pid"], found["name"], found["born"]), ("5", "Yuya Asano", "1997-02-17"))


class FileTest(ReserveCase):
    def test_called_up_cards_leave_the_list_and_others_stay(self):
        rows = reserve.load()
        reserve.take_out([row for row in rows if row["name"] == "Jamie Gittens"])
        self.assertEqual(self.path.read_text(encoding="utf-8"),
                         "name, position, rating, card, proficient, semiproficient\n"
                         "Asano Yuya, RWF, 91.04, Highlight, RWF, RMF\n")

    def test_espn_birth_dates(self):
        self.assertEqual(reserve.parse_born("8/8/2004"), "2004-08-08")
        self.assertIsNone(reserve.parse_born(None))


if __name__ == "__main__":
    unittest.main()
