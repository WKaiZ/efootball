import asyncio
import unittest
from datetime import date
from unittest import mock

import clubs
import efhub
import identity
import standard_numbers

THIS_YEAR = date.today().year


def player(pid, name, age, pos="Left-Back", height=None, club="Jwaneng Galaxy FC"):
    out = {"pid": pid, "name": name, "born": f"{THIS_YEAR - age}-01-01", "pos": pos, "club": club,
           "seen": date.today().isoformat()}
    return {**out, "height": height} if height is not None else out


def fingerprint(age=31, pos="LB", height=175):
    return {"age": age, "height": height, "foot": "left", "prof": [pos], "semi": [], "year": THIS_YEAR,
            "by": THIS_YEAR - age}


class NationalCardTest(unittest.TestCase):
    def pick(self, name, roster, age=31, pos="LB", height=175):
        names = [standard_numbers.normalize_name(name)]
        found, _why = identity.national_card_player(roster, names, fingerprint(age, pos, height), pos)
        return found and found["pid"]

    def test_name_and_age_are_enough(self):
        self.assertEqual(self.pick("Chicco Molefe", [player("1", "Chicco Molefe", 31)]), "1")

    def test_height_is_not_compared(self):
        self.assertEqual(self.pick("Denny Gropper", [player("1", "Denny Gropper", 31, height=190)], height=171), "1")

    def test_one_word_and_initial_names_match(self):
        roster = [player("1", "Chicco Molefe", 31), player("2", "Thabo Maponda", 26)]
        self.assertEqual(self.pick("Molefe", roster), "1")
        self.assertEqual(self.pick("C. Molefe", roster), "1")

    def test_one_word_name_needs_the_position(self):
        self.assertIsNone(self.pick("Molefe", [player("1", "Chicco Molefe", 31, pos="Centre-Forward")]))

    def test_full_name_does_not_need_the_position(self):
        self.assertEqual(self.pick("Chicco Molefe", [player("1", "Chicco Molefe", 31, pos="Centre-Forward")]), "1")

    def test_identical_full_name_outweighs_the_age(self):
        self.assertEqual(self.pick("Tebogo Kopelang", [player("1", "Tebogo Kopelang", 26)], age=24), "1")
        self.assertIsNone(self.pick("Kopelang", [player("1", "Tebogo Kopelang", 26)], age=24))

    def test_position_breaks_a_tie_between_namesakes(self):
        roster = [player("1", "Mamadou Camara", 25, pos="Goalkeeper"), player("2", "Mamadou Camara", 25)]
        self.assertEqual(self.pick("Mamadou Camara", roster, age=25), "2")
        self.assertIsNone(self.pick("Mamadou Camara", [roster[1], {**roster[1], "pid": "3"}], age=25))

    def test_word_order_does_not_matter_when_the_age_differs(self):
        self.assertEqual(self.pick("Kibu Denis", [player("1", "Denis Kibu", 26, pos="Left Winger")], age=28, pos="RWF"),
                         "1")

    def test_split_words_and_doubled_letters_count_as_the_same_word(self):
        roster = [player("1", "Mohamed Abuaagla", 33, pos="Central Midfield"),
                  player("2", "Emad Alsini", 33, pos="Centre-Back")]
        self.assertEqual(self.pick("Abu Agla Abdalla", roster, age=33, pos="DMF"), "1")

    def test_general_position_labels_are_known(self):
        self.assertEqual(self.pick("Khalid Iddi", [player("1", "Khalid Habibu", 25, pos="Midfielder")], age=25,
                                   pos="CMF"), "1")
        self.assertIsNone(self.pick("Khalid Iddi", [player("1", "Khalid Habibu", 25, pos="Striker")], age=25,
                                    pos="CMF"))

    def test_part_of_a_name_accepts_a_secondary_position(self):
        roster = [player("1", "Awad Zaid", 33, pos="Right-Back")]
        names = [standard_numbers.normalize_name("Awad Zayed")]
        fp = fingerprint(33, "CB")
        self.assertIsNone(identity.national_card_player(roster, names, fp, "CB")[0])
        found, _why = identity.national_card_player(roster, names, {**fp, "semi": ["RB"]}, "CB")
        self.assertEqual(found["pid"], "1")

    def test_part_of_a_name_needs_birth_year_and_position(self):
        self.assertEqual(self.pick("Gatito Fernández", [player("1", "Roberto Fernández", 38, pos="Goalkeeper")],
                                   age=38, pos="GK"), "1")
        self.assertIsNone(self.pick("Gatito Fernández", [player("1", "Roberto Fernández", 38)], age=38, pos="GK"))
        self.assertIsNone(self.pick("Gatito Fernández", [player("1", "Roberto Fernández", 37, pos="Goalkeeper")],
                                    age=38, pos="GK"))


class FindPlayerTest(unittest.TestCase):
    def find(self, club, roster, quick=(), age=31, name="Chicco Molefe"):
        entry = {"club": club, "age": age, "height": 175, "foot": "left", "weight": 70, "rating": "62.00",
                 "prof": ["LB"], "semi": [], "gp": 3000, "cap": 40, "t": date.today().isoformat()}
        card = {"id": "179553", "name": name, "pos": "LB", "ovr": 62}

        async def national_roster(session, country):
            return roster

        async def quick_search(session, term):
            return list(quick)

        async def nothing(*args, **kwargs):
            return None

        session = mock.Mock(page=nothing)
        facts = {r["pid"]: r["age"] for r in quick}
        with mock.patch.object(efhub, "load_cache", lambda: {"179553": entry}), \
                mock.patch.object(standard_numbers, "national_roster", national_roster), \
                mock.patch.object(standard_numbers, "quick_search", quick_search), \
                mock.patch.object(standard_numbers, "get_transfermarkt_id", nothing), \
                mock.patch.object(standard_numbers, "name_club_search", nothing), \
                mock.patch.object(standard_numbers, "squad_search", nothing), \
                mock.patch.object(standard_numbers, "pesdb_candidates", lambda *args: []), \
                mock.patch.object(standard_numbers, "known_cards", lambda *args: {}), \
                mock.patch.object(standard_numbers, "card_identity", lambda card: (age, 175)), \
                mock.patch.object(standard_numbers, "card_club", lambda card: club), \
                mock.patch.object(standard_numbers, "fetch_history_sync", lambda pid: []), \
                mock.patch.dict(standard_numbers.ROSTER_FACTS, {p["pid"]: p for p in roster}, clear=True), \
                mock.patch.dict(standard_numbers.QUICK_FACTS, facts, clear=True):
            pid, how, _rejected, _errors = asyncio.run(standard_numbers.find_tm_id(
                session, "botswana", card, [standard_numbers.normalize_name(name)]))
        return pid, how

    def test_card_without_a_club_is_found_on_the_squad_page(self):
        pid, how = self.find("", [player("1", "Chicco Molefe", 31)])
        self.assertEqual(pid, "1")
        self.assertFalse(standard_numbers._needs_reverify({"tm_id": pid, "how": how, "club_ok": True}))

    def test_card_with_another_club_is_not_taken_from_the_squad_page_by_name_and_age(self):
        self.assertIsNone(self.find("Gaborone United", [player("1", "Chicco Molefe", 31)])[0])

    def test_same_club_and_full_name_outweigh_the_age(self):
        quick = [{"pid": "7", "name": "Chicco Molefe", "club": "Gaborone United", "age": 27}]
        self.assertEqual(self.find("Gaborone United", [], quick)[0], "7")
        self.assertIsNone(self.find("Jwaneng Galaxy FC", [], quick)[0])

    def test_a_namesake_of_the_right_age_at_the_club_comes_first(self):
        quick = [{"pid": "7", "name": "Chicco Molefe", "club": "Gaborone United", "age": 55},
                 {"pid": "8", "name": "Chicco Molefe", "club": "Gaborone United", "age": 31}]
        self.assertEqual(self.find("Gaborone United", [], quick)[0], "8")

    def test_dpmm_is_the_brunei_club(self):
        self.assertTrue(clubs.same_club("DPMM FC", "Brunei DPMM FC"))


if __name__ == "__main__":
    unittest.main()
