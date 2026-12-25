import unittest
from unittest import mock

from standard import espn


CARD = {"id": "146749", "name": "Andrew Thomas", "type": "Standard", "pos": "GK", "ovr": 72}
ENTRY = {"rating": 72.5, "prof": ["GK"], "semi": []}


class EspnCardAliasTest(unittest.TestCase):
    def lookup(self, country, existing=()):
        player = {"aliases": {"a. thomas", "andy thomas", "thomas"}, "role": "G", "jersey": 24}
        with mock.patch.object(espn, "current_cards", lambda country, cards: cards), \
                mock.patch.object(espn, "cached_data_only", lambda card: False), \
                mock.patch.object(espn.efhub, "cached_entry", lambda *a, **k: None), \
                mock.patch.object(espn.efhub, "data_only", lambda entry: False), \
                mock.patch.object(espn, "efhub_entry", lambda card: ENTRY), \
                mock.patch.object(espn.cardfetch, "cached_search", lambda *a, **k: ([], None)):
            return espn.espn_lookup(country, player, list(existing), [CARD])

    def test_an_alias_confirms_the_card(self):
        info = self.lookup("usa")
        self.assertEqual((info["outcome"], info.get("card")), ("add", CARD))
        self.assertEqual(info["espn"], "andy thomas")

    def test_without_an_alias_the_card_is_only_suggested(self):
        info = self.lookup("wales")
        self.assertEqual(info["outcome"], "ambiguous")
        self.assertIn("Andrew Thomas #146749", info["reason"])

    def test_an_alias_row_already_in_the_file_is_not_added_twice(self):
        self.assertEqual(self.lookup("usa", ["andrew thomas"])["outcome"], "existing")


if __name__ == "__main__":
    unittest.main()
