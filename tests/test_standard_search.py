import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from unittest import mock

import cardfetch
import efhub
import standard_numbers
from standard import search as search_module
from standard.search import Search
from standard.targets import still_open, target_key
from tests.support import Roster, filler


class World:
    def __init__(self):
        self.lists = {}
        self.efhub = {}
        self.numbers = {}
        self.ranked_calls = []
        self.pending = {}

    def card(self, cid, name, pos, rating, tm_id, numbers, prof=(), semi=()):
        card = {"id": cid, "name": name, "pos": pos, "ovr": int(rating), "max": int(rating), "type": "Standard"}
        self.lists.setdefault(pos, []).append(card)
        self.lists[pos].sort(key=lambda c: -c["ovr"])
        self.efhub[str(cid)] = {"rating": f"{rating:.2f}", "ovr": int(rating), "prof": [pos, *prof],
                                "semi": list(semi), "club": "Test FC", "gp": 1000, "cap": 30}
        self.numbers[cid] = {"club": None, "status": standard_numbers.NUMBERS, "usable": True, "tm_id": tm_id,
                             "numbers": list(numbers), "how": "test", "note": None, "cached": True,
                             "transient": False}
        return card

    def cached_standard_cards(self, country, pos, availability="standard"):
        return list(self.lists.get(pos, []))

    def ranked_cards(self, country, pos=None, plays=None, availability="standard", min_interval=None, label=None):
        if not pos and not plays:
            return iter(sorted((c for cards in self.lists.values() for c in cards), key=lambda c: -c["ovr"]))
        self.ranked_calls.append((tuple(pos or ()), plays))
        return iter(())

    def cached_entry(self, card_id, ovr=None, **kwargs):
        return self.efhub[str(int(card_id))]

    def cached_result(self, country, card):
        return self.numbers[card["id"]]

    def load_pending(self):
        return {k: dict(v) for k, v in self.pending.items()}

    def save_pending(self, data):
        self.pending = {k: dict(v) for k, v in data.items()}


class RecordingSearch(Search):
    def enqueue(self, t, front=False):
        self.__dict__.setdefault("enqueued", []).append(dict(t))
        super().enqueue(t, front)

    def run_target(self, t):
        self.__dict__.setdefault("searched", []).append(target_key(t))
        return super().run_target(t)


class ScriptedSearch(RecordingSearch):
    script = None

    def run_target(self, t):
        self.__dict__.setdefault("searched", []).append(target_key(t))
        card = self.script(self, t)
        if card is None:
            return
        rating, prof, semi = self.efhub_entry(dict(card))
        self.add(dict(card), rating, prof, semi, self.numbers(card), "tried", t)


def is_first_starter(t, slot):
    return t["squad"] == "First" and t["section"] == "starters" and t["slot"] == slot


class SearchCase(unittest.TestCase):
    group = "backup"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="efootball-search-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.world = World()
        self.roster = filler(Roster())
        for k in range(4):
            self.roster.card(f"cb{k}", "CB", 72.0 - k, numbers=[40 + k], name=f"Centre Back {k}")
        self.output = []
        self.patches = None

    def person(self, pid, name, numbers):
        self.roster.player(pid, name=name, numbers=numbers)

    def install(self):
        if self.patches is not None:
            return
        db_path = os.path.join(self.tmp, "pes.db")
        self.roster.conn.commit()
        with closing(sqlite3.connect(db_path)) as disk:
            self.roster.conn.backup(disk)
        world = self.world
        roster = self.roster

        def memory_db():
            memory = sqlite3.connect(":memory:", isolation_level=None)
            self.addCleanup(memory.close)
            roster.conn.backup(memory)
            return memory

        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        for p in [
            mock.patch.multiple(search_module, DB_PATH=db_path, memory_db=memory_db,
                                planned_file_rows=lambda country, plan: [],
                                load_memory_game_data=lambda conn, country, rows: {},
                                load_aliases=lambda country: {}, load_card_cache=lambda: {},
                                load_pending=world.load_pending, save_pending=world.save_pending,
                                country_display_name=lambda country: "Testland"),
            mock.patch.object(search_module.squad_sim, "country_group", return_value=self.group),
            mock.patch.object(search_module.lineup, "latest_lineup", return_value=None),
            mock.patch.object(cardfetch, "cached_standard_cards", world.cached_standard_cards),
            mock.patch.object(cardfetch, "ranked_cards", world.ranked_cards),
            mock.patch.object(cardfetch, "list_status", lambda country, cid: ("standard", None, None)),
            mock.patch.object(efhub, "load_cache", lambda: world.efhub),
            mock.patch.object(efhub, "cached_entry", world.cached_entry),
            mock.patch.object(standard_numbers, "load_entry", lambda cid: None),
            mock.patch.object(standard_numbers, "cached_result", world.cached_result),
        ]:
            self.patches.enter_context(p)

    def start(self, cls=RecordingSearch, script=None):
        self.install()
        if script is not None:
            cls = type("Scripted", (ScriptedSearch,), {"script": staticmethod(script)})
        search = cls(self.roster.country, [], dry_run=False, out=self.output.append)
        base = search.sim
        search.baseline = lambda: base
        return search

    def occupants(self, sim, squad, section, slot):
        sq = next(s for s in sim["squads"] if s["name"] == squad)
        return [s["occupant"]["name"] if s["occupant"] else None for s in sq[section] if s["slot"] == slot]


class KnockOnTest(SearchCase):
    def displacing_cards(self):
        self.roster.card("util", "DMF", 80.0, numbers=[6], name="Utility Man")
        self.person("anchor2", "New Anchor", [16])
        utility = self.world.card(9001, "Utility Man", "CB", 90.0, "util", [6])
        anchor = self.world.card(9002, "New Anchor", "DMF", 79.0, "anchor2", [16])
        return utility, anchor

    def test_knock_on_target_is_searched_and_filled_in_the_same_round(self):
        utility, anchor = self.displacing_cards()
        self.world.lists.clear()

        added_in_round = {}

        def script(search, t):
            if t.get("upgrade") and is_first_starter(t, "CB") and t["before"]["name"] == "Centre Back 0":
                added_in_round["Utility Man"] = search.rounds
                return utility
            if t["origin"].startswith("knock-on of Utility Man") and is_first_starter(t, "DMF"):
                added_in_round["New Anchor"] = search.rounds
                return anchor
            return None

        search = self.start(script=script)
        self.assertEqual(self.occupants(search.sim, "First", "starters", "DMF"), ["Utility Man"])
        result = search.run()

        knock_ons = [t for t in search.enqueued if t["origin"] == "knock-on of Utility Man #9001"]
        self.assertEqual([(t["squad"], t["section"], t["slot"], t["before"]["name"], t["after"]["name"])
                          for t in knock_ons],
                         [("First", "starters", "DMF", "Utility Man", "Dmf 0"),
                          ("First", "substitutes", "DMF", "Dmf 0", "Dmf 1")])
        planned = [(p["tm_name"], p["target"], p["where"]) for p in result["planned"]]
        self.assertEqual(planned, [("Utility Man", "First starters CB", "First starters CB"),
                                   ("New Anchor", "First starters DMF", "First starters DMF")])
        self.assertEqual(added_in_round, {"Utility Man": 1, "New Anchor": 1})
        self.assertEqual(search.rounds, 2)
        self.assertEqual(self.occupants(search.sim, "First", "starters", "DMF"), ["New Anchor"])
        self.assertEqual(self.occupants(search.sim, "First", "substitutes", "DMF"), ["Dmf 0"])
        self.assertEqual(self.occupants(search.sim, "Second", "starters", "DMF"), ["Utility Man"])
        self.assertEqual(result["pending"], [])

    def test_real_search_settles_after_a_knock_on(self):
        self.displacing_cards()
        search = self.start()
        result = search.run()

        planned = {p["tm_name"]: p for p in result["planned"]}
        self.assertEqual(sorted(planned), ["New Anchor", "Utility Man"])
        self.assertEqual(planned["Utility Man"]["where"], "First starters CB")
        self.assertEqual(planned["New Anchor"]["where"], "First substitutes DMF")
        knock_ons = [t for t in search.enqueued if t["origin"] == "knock-on of Utility Man #9001"]
        self.assertEqual([(t["section"], t["slot"], t["before"]["name"], t["after"]["name"]) for t in knock_ons],
                         [("starters", "DMF", "Utility Man", "New Anchor"),
                          ("substitutes", "DMF", "New Anchor", "Dmf 0"),
                          ("wildcard", "WILD1", "Dmf 0", "Dmf 1")])
        self.assertIn(target_key(knock_ons[0]), search.searched)
        self.assertIn("Utility Man", self.occupants(search.sim, "First", "starters", "CB"))
        self.assertEqual(self.occupants(search.sim, "First", "starters", "DMF"), ["New Anchor"])
        self.assertIsNone(result["stopped"])
        self.assertEqual(result["pending"], [])
        self.assertEqual(len(search.searched), len(set(search.searched)))

    def test_planned_card_is_not_added_twice(self):
        self.person("star", "Star Nine", [9])
        self.world.card(9010, "Star Nine", "CF", 85.0, "star", [9])
        search = self.start()
        result = search.run()
        self.assertEqual([p["tm_name"] for p in result["planned"]], ["Star Nine"])
        self.assertEqual(search.changes, 1)


class ConvergenceTest(SearchCase):
    def test_rounds_continue_past_eight_until_nothing_changes(self):
        ladder = []
        for k in range(12):
            pid = f"lad{k}"
            self.person(pid, f"Ladder {k}", [20 + k])
            ladder.append(self.world.card(9100 + k, f"Ladder {k}", "CF", 75.0 + k, pid, [20 + k]))
        self.world.lists.clear()
        given = iter(ladder)

        def one_step_up(search, t):
            if t.get("upgrade") and is_first_starter(t, "CF"):
                return next(given, None)
            return None

        search = self.start(script=one_step_up)
        result = search.run()

        self.assertEqual(len(result["planned"]), 12)
        self.assertEqual(search.rounds, 13)
        self.assertGreater(search.rounds, 8)
        self.assertEqual(self.occupants(search.sim, "First", "starters", "CF"), ["Ladder 11"])
        self.assertTrue(any(line.startswith(f"  {'search':<10} round 13: ") for line in self.output))
        self.assertFalse(any(line.startswith(f"  {'search':<10} round 14: ") for line in self.output))
        self.assertIsNone(result["stopped"])
        self.assertEqual(result["pending"], [])
        self.assertEqual(len(search.searched), len(set(search.searched)))

    def test_round_whose_only_change_replaces_a_planned_card_still_rescans(self):
        self.person("pat", "Pat Pivot", [44])
        first = self.world.card(9201, "Pat Pivot", "CMF", 74.0, "pat", [44])
        better = self.world.card(9202, "Pat Pivot", "CMF", 76.0, "pat", [44])
        self.world.lists.clear()

        def replace_once(search, t):
            if not (t.get("upgrade") and is_first_starter(t, "CMF")):
                return None
            before = t["before"] or {}
            if before.get("name") == "Cmf 0":
                return first
            if before.get("name") == "Pat Pivot" and before.get("rating") == 74.0:
                return better
            return None

        search = self.start(script=replace_once)
        result = search.run()

        self.assertEqual([(p["tm_name"], p["rating"]) for p in result["planned"]], [("Pat Pivot", 76.0)])
        self.assertEqual(search.changes, 2)
        self.assertEqual(search.rounds, 3)
        self.assertIn("upgrade|First|starters|CMF|Pat Pivot|CMF|76.0", search.searched)

    def test_targets_already_searched_are_not_searched_again(self):
        self.person("filler_cf", "Spare Nine", [77])
        spare = self.world.card(9301, "Spare Nine", "CF", 60.0, "filler_cf", [77])
        self.world.lists.clear()
        calls = []

        def try_first_target(search, t):
            calls.append((search.rounds, target_key(t)))
            return spare if len(calls) == 1 else None

        search = self.start(script=try_first_target)
        search.run()
        keys = [k for _round, k in calls]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(search.rounds, 2)
        self.assertEqual(self.occupants(search.sim, "Second", "starters", "CF"), ["Spare Nine"])
        second_round = [k for r, k in calls if r == 2]
        self.assertEqual(second_round, ["upgrade|Second|starters|CF|Spare Nine|CF|60.0"])


class InterruptionTest(SearchCase):
    def test_blocked_search_saves_targets_and_the_next_run_resumes_them(self):
        self.person("star", "Star Nine", [9])
        self.world.card(9010, "Star Nine", "CF", 85.0, "star", [9])

        class Blocking(RecordingSearch):
            def run_target(self, t):
                if is_first_starter(t, "CF"):
                    raise efhub.Blocked("efHUB said slow down")
                return super().run_target(t)

        first = self.start(cls=Blocking)
        result = first.run()
        self.assertEqual(result["stopped"], "efhub.Blocked: efHUB said slow down")
        self.assertEqual(result["planned"], [])
        saved = self.world.pending["testland"]["targets"]
        self.assertTrue(any(is_first_starter(t, "CF") for t in saved))
        self.assertTrue(all(t["dry_run"] is False for t in saved))
        self.assertEqual({target_key(t) for t in saved}, {target_key(t) for t in result["pending"]})

        second = self.start()
        result = second.run()
        self.assertIsNone(result["stopped"])
        self.assertEqual([p["tm_name"] for p in result["planned"]], ["Star Nine"])
        resumed = [t for t in second.enqueued if t["origin"].startswith("pending since ")]
        self.assertEqual(len(resumed), len(saved))
        self.assertEqual(self.world.pending, {})


class NationWithoutPlayersTest(SearchCase):
    def setUp(self):
        super().setUp()
        self.roster = Roster()

    def test_no_cards_on_pesdb_ends_the_search_without_searching_any_slot(self):
        search = self.start()
        result = search.run()
        self.assertTrue(search.enqueued)
        self.assertEqual(search.__dict__.get("searched", []), [])
        self.assertEqual(self.world.ranked_calls, [])
        self.assertEqual((result["planned"], result["pending"], result["stopped"]), ([], [], None))
        self.assertEqual(self.world.pending, {})
        self.assertTrue(any("no Standard cards on pesdb for testland" in line for line in self.output))

    def test_cards_on_pesdb_are_added(self):
        self.person("star", "Star Nine", [9])
        self.world.card(9010, "Star Nine", "CF", 70.0, "star", [9])
        result = self.start().run()
        self.assertEqual([p["tm_name"] for p in result["planned"]], ["Star Nine"])

    def test_card_of_another_nationality_is_searched_without_cards_of_its_own(self):
        self.person("star", "Star Nine", [9])
        card = self.world.card(9010, "Star Nine", "CF", 70.0, "star", [9])
        self.world.lists.clear()
        foreign = [{**card, "nation": "elsewhere", "foreign": True}]
        with mock.patch.object(Search, "_foreign_cards", lambda search: foreign):
            result = self.start().run()
        self.assertEqual([p["tm_name"] for p in result["planned"]], ["Star Nine"])
        self.assertFalse(any("no Standard cards on pesdb" in line for line in self.output))

    def test_unreachable_pesdb_keeps_the_targets_for_the_next_run(self):
        search = self.start()
        with mock.patch.object(cardfetch, "ranked_cards", side_effect=cardfetch.Unavailable("pesdb is down")):
            result = search.run()
        self.assertIn("pesdb is down", result["stopped"])
        self.assertEqual({target_key(t) for t in result["pending"]}, {target_key(t) for t in search.enqueued})
        self.assertIn("testland", self.world.pending)


class CardListTest(SearchCase):
    def test_backup_wing_places_also_search_second_strikers(self):
        search = self.start()
        wing = {"squad": "Second", "section": "substitutes", "slot": "RWF"}
        self.assertEqual(search.tiers(wing), [("main", ["RWF"]), ("main", ["SS"]), ("proficient", ["RWF"]),
                                              ("semi", ["RWF"])])
        self.assertEqual(search.tiers({**wing, "section": "starters"}), [("main", ["RWF"]), ("proficient", ["RWF"])])
        self.assertEqual(search.tiers({**wing, "slot": "AMF"}), [("main", ["AMF"]), ("proficient", ["AMF"]),
                                                                ("semi", ["AMF"])])

    def test_a_card_dropped_between_list_pages_is_still_searched(self):
        self.person("star", "Star Nine", [9])
        self.person("lost", "Lost Nine", [19])
        self.world.card(9010, "Star Nine", "CF", 70.0, "star", [9])
        lost = self.world.card(9011, "Lost Nine", "CF", 80.0, "lost", [19])
        self.world.lists["CF"].remove(lost)
        with mock.patch.object(cardfetch, "known_cards", lambda country, positions: [lost] if "CF" in positions else []):
            result = self.start().run()
        self.assertEqual(sorted(p["tm_name"] for p in result["planned"]), ["Lost Nine", "Star Nine"])

    def test_known_cards_come_from_every_current_list_of_the_nation(self):
        def card(cid, pos, ovr):
            return {"id": cid, "name": cid, "pos": pos, "ovr": ovr}

        seen = {"1": [(1, "standard", "testland", card("1", "CF", 70)), (5, "standard", "testland", card("1", "SS", 71))],
                "2": [(1, "standard", "testland", card("2", "CF", 75))],
                "3": [(1, "unavailable", "testland", card("3", "CF", 90))],
                "4": [(1, "standard", "elsewhere", card("4", "CF", 80))]}
        with mock.patch.object(cardfetch, "_list_index", lambda: (seen, {})):
            self.assertEqual([c["id"] for c in cardfetch.known_cards("testland", ["CF", "SS"])], ["2", "1"])
            self.assertEqual([c["id"] for c in cardfetch.known_cards("testland", ["CF"])], ["2"])


class GoalkeeperTiersTest(SearchCase):
    def gk_target(self, search, section):
        sq = search.sim["squads"][0]
        slot = next(s for s in sq[section] if s["slot"] == "GK")
        return {"squad": "First", "section": section, "slot": "GK", "reason": "upgrade", "upgrade": True,
                "before": slot["occupant"], "after": slot["occupant"], "origin": "test"}

    def test_gk_targets_search_only_direct_goalkeepers_without_outfield_gk_familiarity(self):
        search = self.start()
        self.assertFalse(search.outfield_gk_familiarity)
        self.assertEqual(search.tiers(self.gk_target(search, "starters")), [("main", ["GK"])])
        self.assertEqual(search.tiers(self.gk_target(search, "substitutes")), [("main", ["GK"])])
        cb = {"squad": "First", "section": "substitutes", "slot": "CB"}
        self.assertEqual(search.tiers(cb), [("main", ["CB"]), ("proficient", ["CB"]), ("semi", ["CB"])])

    def test_full_search_finds_a_direct_goalkeeper_and_never_asks_outfield_lists_for_gk(self):
        self.person("keeper", "Keeper Plus", [13])
        self.world.card(9401, "Keeper Plus", "GK", 80.0, "keeper", [13])
        search = self.start()
        result = search.run()
        self.assertEqual([(p["tm_name"], p["where"]) for p in result["planned"]],
                         [("Keeper Plus", "First starters GK")])
        self.assertTrue(any(plays for _pos, plays in self.world.ranked_calls))
        self.assertEqual([plays for _pos, plays in self.world.ranked_calls if plays and plays[0] == "GK"], [])

    def test_outfield_card_with_gk_familiarity_in_efhub_data_restores_the_tiers(self):
        self.world.efhub["123"] = {"rating": "70.00", "ovr": 70, "prof": ["CB"], "semi": ["GK"], "club": "X"}
        search = self.start()
        self.assertTrue(search.outfield_gk_familiarity)
        self.assertEqual(search.tiers(self.gk_target(search, "substitutes")),
                         [("main", ["GK"]), ("proficient", ["GK"]), ("semi", ["GK"])])
        search.run()
        gk_plays = sorted(plays for _pos, plays in self.world.ranked_calls if plays and plays[0] == "GK")
        self.assertEqual(gk_plays, [("GK", 1)] * 2 + [("GK", 2)] * 4)
        self.assertTrue(all("GK" not in pos for pos, plays in self.world.ranked_calls if plays and plays[0] == "GK"))

    def test_outfield_row_with_gk_familiarity_in_game_data_restores_the_tiers(self):
        self.roster.card("libero", "CB", 66.0, numbers=[55], semi=("GK",), name="Libero")
        search = self.start()
        self.assertTrue(search.outfield_gk_familiarity)
        self.assertEqual(search.tiers(self.gk_target(search, "starters")),
                         [("main", ["GK"]), ("proficient", ["GK"])])

    def test_goalkeeper_cards_listing_gk_do_not_count_as_outfield_familiarity(self):
        self.world.efhub["124"] = {"rating": "70.00", "ovr": 70, "prof": ["GK"], "semi": [], "club": "X"}
        self.world.efhub["125"] = {"rating": "70.00", "ovr": 70, "prof": [], "semi": [], "pesdb_pos": "GK"}
        search = self.start()
        self.assertFalse(search.outfield_gk_familiarity)


class TargetStateTest(unittest.TestCase):
    def test_target_key_includes_kind_slot_and_before_occupant(self):
        t = {"squad": "First", "section": "starters", "slot": "CB", "before": {"name": "A", "position": "CB",
                                                                             "rating": 70.0}}
        self.assertEqual(target_key(t), "worse|First|starters|CB|A|CB|70.0")
        self.assertEqual(target_key({**t, "upgrade": True}), "upgrade|First|starters|CB|A|CB|70.0")
        self.assertEqual(target_key({**t, "before": None}), "worse|First|starters|CB|None|None|None")

    def test_upgrade_target_closes_once_the_occupant_changes(self):
        occ = {"name": "A", "position": "CB", "rating": 70.0, "card_type": "Standard", "player_id": "a"}
        other = {**occ, "name": "B", "player_id": "b", "rating": 75.0}
        t = {"squad": "First", "section": "starters", "slot": "CB", "upgrade": True, "before": occ, "after": occ}
        sim = {"squads": [{"name": "First", "starters": [{"slot": "CB", "occupant": occ}]}]}
        self.assertTrue(still_open(t, sim))
        sim["squads"][0]["starters"][0]["occupant"] = other
        self.assertFalse(still_open(t, sim))


if __name__ == "__main__":
    unittest.main()
