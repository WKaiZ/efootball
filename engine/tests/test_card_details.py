import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import carddetails
import cardfetch
import efhub
import reserve_store
import update_card_details
from common import playerfile
from tests import ROOT

TODAY = date(2026, 12, 20)
CARD = "88000000000001"
BOOSTS = {"left": [{"id": 1, "name": "None", "stats": {}},
                   {"id": 7, "name": "Aerial +2 ", "stats": {"heading": 2, "jump": 2, "speed": 0}}],
          "right": [{"id": 9, "name": "Total Package +3", "stats": {"speed": 3}, "variable": True}]}


def page(level_cap=31, left=7, right=1):
    player = {"player": {"id": CARD, "name": "Test Player", "overallRating": 88, "levelCap": level_cap, "age": 27,
                         "height": 190, "weight": 85, "preferredFoot": "Right", "weakFootUsage": 2, "form": 2,
                         "injuryResistance": 0, "comSkills": ["earlyCross"],
                         "playerModel": {key: 7 for key, *_ in carddetails.BODY + carddetails.PHYSICS}}}
    props = {"baseStats": {key: 70 for key in carddetails.STAT_KEYS}, "position": "SS", "height": 190,
             "weakFootAccuracy": 3, "playingStyle": "Deep-Lying Forward", "initialLevelCap": level_cap,
             "initialBoostLeftId": left, "initialBoostRightId": right,
             "additionalPositions": [{"position": "CF", "familiarity": 2}, {"position": "CB", "familiarity": 1}],
             "playerSkills": ["hellTrick", "gkLongThrow"]}
    flight = json.dumps(player, separators=(",", ":")) + json.dumps(props, separators=(",", ":"))
    return f"self.__next_f.push([1,{json.dumps(flight)}])"


class CardTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "details.json")

    def refresh(self, ids, pages, limit=20, kind="Epic"):
        logged = []
        with mock.patch.object(efhub, "_fetch", side_effect=pages) as fetch, \
                mock.patch.object(efhub, "get_boosts", return_value=BOOSTS), \
                mock.patch.object(cardfetch, "_pace"), mock.patch.object(cardfetch, "_fetch", return_value=""):
            cache = carddetails.refresh([(card, 90.0, kind) for card in ids], TODAY, logged.append, limit, self.path)
        return cache, fetch.call_count, logged

    def entry(self):
        return {**carddetails.parse(page(), CARD, BOOSTS), "pack": "Test"}

    def rating(self, entry, levels):
        return carddetails.rate(entry, carddetails.trained(dict(zip(carddetails.STAT_KEYS, entry["stats"])), levels))


class CardDetailsTest(CardTestCase):
    def test_reads_the_card_from_its_page(self):
        card = carddetails.parse(page(), CARD, BOOSTS)
        self.assertEqual((card["name"], card["pos"], card["prof"], card["semi"]), ("Test Player", "SS", ["CF"], ["CB"]))
        self.assertEqual((card["usage"], card["accuracy"], card["form"], card["injury"]),
                         ("Occasionally", "Very high", "Unwavering", "Low"))
        self.assertEqual(card["skills"], ["Heel Trick", "GK Long Throw"])
        self.assertEqual(card["boosters"], [["Aerial +2", {"heading": 2, "jump": 2}, ""]])

    def test_a_second_default_booster_is_kept_with_its_kind(self):
        card = carddetails.parse(page(right=9), CARD, BOOSTS)
        self.assertEqual(card["boosters"][1], ["Total Package +3", {"speed": 3}, "variable"])

    def test_an_unknown_booster_is_not_dropped_silently(self):
        with self.assertRaises(efhub.EfhubError):
            carddetails.parse(page(left=99), CARD, BOOSTS)

    def test_a_saved_card_is_not_read_again(self):
        self.refresh([CARD], [page()])
        self.assertEqual(self.refresh([CARD, CARD], [])[1], 0)

    def test_style_only_entry_still_needs_full_details(self):
        rows = [(CARD, 90.0, "Epic")]
        cache = {CARD: {"styles": ["Goal Poacher"]}}
        self.assertEqual(carddetails.due(rows, cache, TODAY), [(CARD, "Epic")])
        self.assertEqual(carddetails.published(rows, cache)["cards"], {})

    def test_a_card_without_a_level_cap_is_read_again_after_a_week(self):
        cache = {CARD: {"cap": 1, "t": "2026-12-14"}}
        self.assertEqual(carddetails.due([(CARD, 90.0, "Epic")], cache, TODAY), [])
        cache[CARD]["t"] = "2026-12-13"
        self.assertEqual(carddetails.due([(CARD, 90.0, "Epic")], cache, TODAY), [(CARD, "Epic")])
        self.assertEqual(carddetails.due([(CARD, 90.0, "Highlight")], cache, TODAY), [])

    def test_a_standard_card_is_read_again_when_its_rating_changed(self):
        cache = {CARD: {**self.entry(), "t": "2026-12-01"}}
        rating = self.rating(self.entry(), [0] * 10)
        self.assertEqual(carddetails.due([(CARD, rating, "Standard")], cache, TODAY), [])
        self.assertEqual(carddetails.due([(CARD, rating + 1, "Standard")], cache, TODAY), [(CARD, "Standard")])

    def test_reads_the_best_card_types_first_and_the_highest_ratings_in_each(self):
        rows = [("1", 99.0, "Standard"), ("2", 98.0, "Highlight"), ("3", 90.0, "Showtime"),
                ("4", 91.0, "BigTime"), ("5", 88.0, "Epic"), ("6", 95.0, "Epic"),
                ("5", 80.0, "Epic")]
        self.assertEqual([card for card, _ in carddetails.due(rows, {}, TODAY)], ["6", "5", "4", "3", "2", "1"])

    def test_a_run_stops_at_the_limit(self):
        cache, calls, _ = self.refresh(["5", "6", CARD], [page().replace(CARD, "5"), page().replace(CARD, "6")], limit=2)
        self.assertEqual((sorted(cache), calls), (["5", "6"], 2))

    def test_a_block_stops_and_an_unreadable_page_is_skipped(self):
        cache, calls, _ = self.refresh(["5", CARD], ["changed page", page()])
        self.assertEqual((list(cache), calls), ([CARD], 2))
        cache, calls, _ = self.refresh(["5", "6"], efhub.Blocked("HTTP 403"))
        self.assertEqual((list(cache), calls), ([CARD], 1))

    def test_a_page_with_missing_stats_does_not_stop_the_build(self):
        cache, _, logged = self.refresh([CARD], [page().replace("stamina", "energy")])
        self.assertEqual(cache, {})
        self.assertIn("fail", logged[-1])

    def published(self, entry, rating, known, kind="Epic"):
        with mock.patch.object(carddetails, "builds", return_value={carddetails.same_card(entry): known}):
            data = carddetails.published([(CARD, rating, kind)], {CARD: entry})
        return data["cards"][carddetails.key(CARD, rating)]

    def test_shows_the_build_that_gives_the_rating_in_the_players_file(self):
        entry = self.entry()
        low, high = [0, 4] + [0] * 8, [8, 0, 8] + [0] * 7
        for levels in (low, high):
            card = self.published(entry, self.rating(entry, levels), [low, high])
            self.assertEqual((card["levels"], card["rating"]), (levels, self.rating(entry, levels)))

    def test_uses_the_max_build_when_the_rating_is_that_one(self):
        entry = self.entry()
        levels = carddetails.max_levels(entry)
        card = self.published(entry, self.rating(entry, levels), [])
        self.assertEqual(card["levels"], levels)
        self.assertLessEqual(card["points"][0], card["points"][1])

    def test_a_build_saved_under_another_number_of_the_same_card_is_found(self):
        path = os.path.join(os.path.dirname(self.path), "builds.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write(",".join(["card_id", *carddetails.TRAINING_KEYS]) + "\n1,4" + ",0" * 9 + "\n2,9" + ",0" * 9 + "\n3,5" + ",0" * 9 + "\n")
        other = {**self.entry(), "stats": [70] * 25 + [71]}
        found = carddetails.builds({"1": self.entry(), "2": other, CARD: self.entry()}, path)
        self.assertEqual(found[carddetails.same_card(self.entry())], [[4] + [0] * 9])

    def test_a_build_is_used_also_while_the_level_cap_is_unknown(self):
        entry, levels = {**self.entry(), "cap": 1}, [0, 0, 0, 0, 8, 0, 0, 0, 0, 0]
        card = self.published(entry, self.rating(entry, levels), [levels])
        self.assertEqual((card["levels"], card["points"]), (levels, [12, 12]))

    def test_a_rating_no_build_gives_is_published_without_one(self):
        card = self.published(self.entry(), 12.34, [[1] * 10])
        self.assertNotIn("levels", card)
        self.assertNotIn("zones", card)

    def test_a_card_rated_without_training_has_a_rating_but_no_build(self):
        rating = self.rating(self.entry(), [0] * 10)
        card = self.published(self.entry(), rating, [], "Standard")
        self.assertEqual(card["rating"], rating)
        self.assertNotIn("levels", card)

    def test_a_standard_card_stays_at_level_1_even_if_its_rating_is_the_max_build(self):
        entry = self.entry()
        card = self.published(entry, carddetails.default_rating(entry), [], "Standard")
        self.assertNotIn("levels", card)
        self.assertEqual(card["stats"][0], [70, 0])

    def test_a_trending_card_shows_its_booster_but_no_build(self):
        entry = {**self.entry(), "cap": 1}
        card = self.published(entry, self.rating(entry, [0] * 10), [], "Highlight")
        self.assertNotIn("levels", card)
        self.assertEqual(card["stats"][carddetails.STAT_KEYS.index("heading")], [72, 2])
        self.assertGreater(card["boosted"], card["rating"])

    def test_guesses_the_level_cap_from_the_rating_when_efhub_has_none(self):
        entry = self.entry()
        levels = carddetails.max_levels({**entry, "cap": 32})
        card = self.published({**entry, "cap": 1}, self.rating(entry, levels), [])
        self.assertEqual((card["levels"], card["points"]), (levels, [62, 62]))

    def test_boosters_count_in_the_stats_but_not_in_the_position_ratings(self):
        entry = self.entry()
        levels = [0, 0, 0, 0, 0, 4, 0, 0, 0, 0]
        card = self.published(entry, self.rating(entry, levels), [levels])
        self.assertEqual(card["stats"][carddetails.STAT_KEYS.index("heading")], [76, 2])
        self.assertGreater(card["boosted"], card["rating"])
        self.assertEqual(card["zones"]["SS"], int(card["rating"]))


class HighlightRatingsTest(CardTestCase):
    def found(self, rating, kind="Highlight", pos="SS", entry=None):
        logged = []
        row = [pos, rating, kind, "SS", "", False, f"https://x/player_cards/{CARD}_l.png", "5"]
        found = update_card_details.corrections({"japan": [{"name": "Test Player", "rows": [row]}]},
                                                {CARD: entry or self.entry()}, logged.append)
        return dict(found), logged

    def test_a_highlight_gets_the_rating_of_the_max_build(self):
        best = carddetails.default_rating(self.entry())
        self.assertEqual(self.found(best), ({}, []))
        self.assertEqual(self.found(best - 0.4)[0], {"japan": [("Test Player", "SS", best - 0.4, best)]})

    def test_a_trending_card_gets_its_own_rating(self):
        entry = {**self.entry(), "cap": 1}
        own = self.rating(entry, [0] * 10)
        self.assertEqual(self.found(own + 0.3, entry=entry)[0], {"japan": [("Test Player", "SS", own + 0.3, own)]})

    def test_other_card_types_keep_their_rating(self):
        for kind in ("Epic", "BigTime", "Showtime", "Standard"):
            self.assertEqual(self.found(90.0, kind), ({}, []))

    def test_a_card_that_looks_like_the_wrong_one_is_only_reported(self):
        best = carddetails.default_rating(self.entry())
        for found, logged in (self.found(best - 5), self.found(best - 0.4, pos="CF")):
            self.assertEqual((found, len(logged)), ({}, 1))

    def test_overwrites_the_players_file_and_keeps_the_card_image(self):
        folder = Path(self.path).parent
        row = {"name": "Test Player", "position": "SS", "rating": 94.98, "recent": False, "card_type": "Highlight",
               "proficient_positions": "SS", "semiproficient_positions": ""}
        playerfile.write(folder / "japan.csv", [row, {**row, "card_type": "Standard", "rating": 70.0}])
        cards = {"cards": {"japan|test player|SS|Highlight|94": {"id": CARD, "rating": "94.98", "status": "likely"}}}
        changed = update_card_details.overwrite({"japan": [("Test Player", "SS", 94.98, 95.02)]}, cards, TODAY, folder, lambda text: None)
        self.assertEqual(changed, ["japan"])
        self.assertEqual([r["rating"] for r in playerfile.read(folder / "japan.csv")], [95.02, 70.0])
        self.assertEqual(cards["cards"], {"japan|test player|SS|Highlight|95": {
            "id": CARD, "rating": "95.02", "status": "likely", "asof": "2026-12-20"}})

    def test_a_reserve_card_keeps_its_saved_player(self):
        store = {reserve_store.entry_key("Test Player", "SS", "Highlight", 94.98): {"pid": "5"}}
        with mock.patch.object(update_card_details.cachedb, "get", lambda ns, key: store.get(key)), \
                mock.patch.object(update_card_details.cachedb, "put", lambda ns, key, value: store.__setitem__(key, value)), \
                mock.patch.object(update_card_details.cachedb, "delete", lambda ns, keys: [store.pop(key) for key in keys]):
            update_card_details.move_card({}, "_reserve", "Test Player", "SS", 94.98, 95.02, TODAY)
        self.assertEqual(store, {reserve_store.entry_key("Test Player", "SS", "Highlight", 95.02): {"pid": "5"}})


class RepositoryBuildsTest(unittest.TestCase):
    def test_wide_midfielder_base_ratings_match_published_cards(self):
        cache = carddetails.load()
        for card, position, expected in (
            ("52895743595540", "RMF", 94),  # Pedro Porro
            ("105800077026754", "LMF", 81),  # Andrea Cambiaso
        ):
            with self.subTest(card=card, position=position):
                entry = cache[card]
                self.assertEqual(entry["pos"], position)
                stats = dict(zip(carddetails.STAT_KEYS, entry["stats"]))
                score = efhub._raw_score(position, entry["height"], entry["wf"], stats)
                self.assertEqual((score + 500) // 1000, expected)

    def test_every_build_fits_its_points_and_gives_its_rating(self):
        cache, wrong = carddetails.load(), []
        for row in carddetails._rows(carddetails.BUILDS_PATH):
            entry, levels = cache.get(row["card_id"]), carddetails._levels(row)
            if not entry:
                continue
            stats = carddetails.trained(dict(zip(carddetails.STAT_KEYS, entry["stats"])), levels)
            rating, used = carddetails.rate(entry, stats), sum(map(carddetails.cost, levels))
            if abs(rating - float(row["rating"])) > 0.001 or used > max(int(row["points_available"]), carddetails.points(entry["cap"])):
                wrong.append((entry["name"], row["rating"], rating))
        self.assertEqual(wrong, [])

    def test_the_workflow_commits_every_file_the_build_writes(self):
        workflow = (ROOT.parent / ".github" / "workflows" / "site.yml").read_text(encoding="utf-8")
        self.assertIn("docs/cards.json", workflow)
        self.assertIn("update_card_details.py 23", workflow)
