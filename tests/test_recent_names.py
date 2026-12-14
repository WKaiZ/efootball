import unittest

from jersey_fetch.constants import ESPN_TEAM_ID_OVERRIDES
from jersey_fetch.espn import map_recent_players_with_unmatched
from jersey_fetch.lineup import row_profile
from jersey_fetch.names import normalize_name
from jersey_fetch.players_file import country_display_name


def recent(country, rows, squad, event_id="1"):
    profiles = {normalize_name(name): row_profile(name, positions) for name, positions in rows.items()}
    roster = [{"aliases": set(aliases), "jersey": jersey, "role": role, "athlete_id": None}
              for aliases, jersey, role in squad]
    match = {"event_id": event_id, "country": country_display_name(country), "date": "2026-11-17",
             "season": "2026", "roster": roster}
    flags, numbers, unmatched = map_recent_players_with_unmatched(profiles, match)
    return {key: numbers[key]["number"] for key, flag in flags.items() if flag}, len(unmatched)


class RecentNames(unittest.TestCase):
    def test_togo(self):
        rows = {"Dakonam Djené": ["CB"], "Jean Claude": ["CMF"]}
        squad = [({"djene"}, 21, "M"),
                 ({"claude aziangbe", "k. claude aziangbe", "kodjo jean claude aziangbe"}, 29, "D")]
        self.assertEqual(recent("togo", rows, squad), ({"dakonam djene": 21, "jean claude": 29}, 0))

    def test_sudan_brothers_stay_apart(self):
        rows = {"Mo Eisa": ["CF"], "Abo Eisa": ["LMF"]}
        squad = [({"eisa", "m. eisa", "mohamed eisa"}, 11, "F"),
                 ({"abbaker", "m. abbaker", "mustafa eisa abbaker"}, 1, "G"),
                 ({"a. eisa", "abobaker eisa", "eisa"}, 20, "F")]
        self.assertEqual(recent("sudan", rows, squad), ({"mo eisa": 11, "abo eisa": 20}, 1))

    def test_other_spellings(self):
        for country, row, positions, aliases, jersey, role in (
            ("gambia", "Ebou Adams", ["CMF"], {"adams", "e. adams", "ebrima adams"}, 8, "M"),
            ("malta", "Ilyas Chouaref", ["AMF"], {"chouaref", "y. chouaref", "ylyas chouaref"}, 20, "M"),
            ("madagascar", "Ylan El Hadary", ["LWF"],
             {"e. raheriniaina", "el hadary raheriniaina", "raheriniaina"}, 11, "M"),
            ("australia", "Tom Glover", ["GK"], {"glover", "t. glover", "thomas glover"}, 1, "G"),
            ("united-arab-emirates", "Hamad Al-Meqbaali", ["GK"],
             {"al meqebaali", "h. al meqebaali", "hamad al meqebaali"}, 1, "G"),
        ):
            with self.subTest(country=country):
                self.assertEqual(recent(country, {row: positions}, [(aliases, jersey, role)]),
                                 ({normalize_name(row): jersey}, 0))

    def test_angola_domingos_is_not_miro(self):
        rows = {"Domingos Andrade": ["DMF"]}
        squad = [({"miro", "miro pinto domingos", "pinto domingos"}, 15, "F"), ({"domingos"}, 2, "M")]
        self.assertEqual(recent("angola", rows, squad, "401927178"), ({"domingos andrade": 2}, 1))

    def test_teams_espn_search_misses(self):
        for country in ("macau-china", "sri-lanka"):
            self.assertIn(normalize_name(country_display_name(country)), ESPN_TEAM_ID_OVERRIDES)


class ClosestRowTest(unittest.TestCase):
    def test_the_exact_name_beats_a_similar_one_whatever_the_row_order(self):
        player = {"aliases": {"l. myung-jae", "lee myung-jae", "myung-jae"}, "role": "D", "jersey": 2}
        match = {"country": "Korea Republic", "season": "2026", "date": "2026-11-17", "event_id": "1",
                 "roster": [player]}
        rows = {"myung-joo lee": {"name": "Myung-joo Lee", "roles": {"M", "D"}},
                "myung-jae lee": {"name": "Myung-jae Lee", "roles": {"M", "D"}}}
        for order in (list(rows), list(reversed(rows))):
            flags, numbers, unmatched = map_recent_players_with_unmatched({k: rows[k] for k in order}, match)
            self.assertEqual([k for k, v in flags.items() if v], ["myung-jae lee"])
            self.assertEqual(numbers["myung-jae lee"]["number"], 2)
            self.assertEqual(unmatched, [])


if __name__ == "__main__":
    unittest.main()
