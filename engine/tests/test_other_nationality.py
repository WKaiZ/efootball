import unittest
from unittest import mock

import cardfetch


def card(cid, name, pos="CF", ovr=70, kind="Standard"):
    return {"id": cid, "name": name, "pos": pos, "ovr": ovr, "max": ovr, "type": kind}


def entry(at, *cards):
    return {"cards": list(cards), "pages": 1, "truncated": False, "fetched_at": at}


class CardsNamedTest(unittest.TestCase):
    def named(self, lists, names, country):
        with mock.patch.object(cardfetch, "list_entries", lambda prefix="": lists):
            return cardfetch.cards_named(names, country)

    def test_card_on_another_nation_list_is_found_with_its_nation(self):
        lists = {"standard|germany|CF": entry(10, card("1", "Ryan Naderi"), card("2", "Someone Else"))}
        found = self.named(lists, ["Ryan Naderi"], "czechia")
        self.assertEqual([(c["id"], c["nation"]) for c in found], [("1", "germany")])

    def test_names_match_without_accents_or_case(self):
        lists = {"standard|france|CF": entry(10, card("1", "Henrick Do Marcolino"))}
        self.assertEqual([c["id"] for c in self.named(lists, ["henrick do marcolino"], "gabon")], ["1"])

    def test_card_already_on_the_nation_list_is_left_to_the_normal_walk(self):
        lists = {"standard|france|CF": entry(10, card("1", "Thierno Barry")),
                 "standard|guinea|*": entry(11, card("1", "Thierno Barry"))}
        self.assertEqual(self.named(lists, ["Thierno Barry"], "guinea"), [])

    def test_card_listed_unavailable_later_is_dropped(self):
        lists = {"standard|france|CF": entry(10, card("1", "Thierno Barry")),
                 "search|unavailable|thierno barry|*": entry(20, card("1", "Thierno Barry"))}
        self.assertEqual(self.named(lists, ["Thierno Barry"], "guinea"), [])

    def test_special_cards_and_other_names_are_ignored(self):
        lists = {"standard|france|CF": entry(10, card("1", "Thierno Barry", kind="Epic"), card("2", "Barry"))}
        self.assertEqual(self.named(lists, ["Thierno Barry"], "guinea"), [])

    def test_cards_come_highest_rated_first(self):
        lists = {"standard|france|CF": entry(10, card("1", "Ab Cd", ovr=60)),
                 "search|standard|ab cd|*": entry(12, card("2", "Ab Cd", pos="CB", ovr=74))}
        found = self.named(lists, ["Ab Cd"], "guinea")
        self.assertEqual([(c["id"], c["nation"]) for c in found], [("2", None), ("1", "france")])


if __name__ == "__main__":
    unittest.main()
