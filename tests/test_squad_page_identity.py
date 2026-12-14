import asyncio
import unittest
from contextlib import ExitStack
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


class SquadPageFingerprintTest(unittest.TestCase):
    def pick(self, card_name, roster_name):
        roster = [player("1", roster_name, 20, height=177)]
        card = {"id": "179553", "name": card_name, "pos": "LB", "ovr": 60}
        return standard_numbers.roster_fingerprint(card, fingerprint(20, "LB", 177), roster, {}, {})[0]

    def test_birth_year_foot_height_and_position_need_part_of_the_name(self):
        self.assertEqual(self.pick("Andrew Moran", "Andy Moran"), "1")
        self.assertIsNone(self.pick("Dilshod Abdullayev", "Bekhruz Uktamov"))


class ClubSquadPageTest(unittest.TestCase):
    def find(self, name, players, age, pos="LB", club="Al-Faisaly SC"):
        card = {"id": "179553", "name": name, "pos": pos, "ovr": 62}

        async def find_club(session, wanted, errors, label):
            return {"id": "1", "name": club}

        async def squad_players(session, team):
            return players

        async def tm_club(p, pid):
            return club

        facts = {p["pid"]: p["age"] for p in players}
        with mock.patch.object(standard_numbers, "find_club", find_club), \
                mock.patch.object(standard_numbers, "squad_players", squad_players), \
                mock.patch.object(standard_numbers, "tm_club", tm_club), \
                mock.patch.object(standard_numbers, "cached_tm_club", lambda pid: {"club": club, "profile": True}), \
                mock.patch.object(standard_numbers, "club_entry", lambda pid: {"club": club, "profile": True}), \
                mock.patch.object(standard_numbers, "card_identity", lambda card: (age, 189)), \
                mock.patch.object(standard_numbers, "card_fp", lambda card, fetch=True: None), \
                mock.patch.object(standard_numbers, "identity_facts",
                                  lambda card, pid: (abs(age - facts[pid]) <= 1, "facts", None)), \
                mock.patch.object(standard_numbers, "club_compare", lambda *args: (True, "same club")), \
                mock.patch.object(standard_numbers, "record_identity", lambda *args: ""):
            hit = asyncio.run(standard_numbers.squad_search(
                None, card, club, [standard_numbers.normalize_name(name)], "Jordan", {}, []))
        return hit and hit[0]

    @staticmethod
    def member(pid, name, age, pos):
        return {"pid": pid, "name": name, "age": age, "pos": pos, "nations": ["Jordan"], "born": None}

    def test_birth_year_height_and_position_at_the_club_need_part_of_the_name(self):
        def found(card_name, tm_name):
            card = {"id": "179553", "name": card_name, "pos": "LB", "ovr": 60}
            players = [player("1", tm_name, 21, height=185)]
            return [p["pid"] for p in standard_numbers.squad_fingerprint(card, fingerprint(21, "LB", 185), players)]

        self.assertEqual(found("Mohammad Al-Rashidi", "Mohammad Frieh"), ["1"])
        self.assertEqual(found("Mansour Al Balushi", "Amadou Niang"), [])
        self.assertEqual(found("Carlos Renteria", "Neneco"), ["1"])

    def test_a_club_with_a_short_name_gets_a_second_search_term(self):
        self.assertEqual(standard_numbers.club_core_term("Al Ain FC"), "al-ain")
        self.assertEqual(standard_numbers.club_core_term("Al Wasl FC"), "wasl")
        self.assertIsNone(standard_numbers.club_core_term("FC RB"))

    def test_a_club_listed_under_a_longer_name_is_found(self):
        def club(cid, name, country="Japan"):
            return {"id": cid, "name": name, "squad": 25, "country": country}

        results = [club("16032", "Hokkaido Consadole Sapporo"), club("26732", "Hokkaido Consadole Sapporo U18"),
                   club("92099", "Hokkaido Consadole Sapporo Jugend")]
        found = standard_numbers.pick_clubs("Consadole Sapporo", results, "Korea Republic")
        self.assertEqual((found["id"], found["reserve"]["id"]), ("16032", "26732"))
        self.assertIsNone(standard_numbers.pick_clubs("Consadole Sapporo", results[1:2], "Korea Republic"))
        two = [club("1", "Great North Star Rovers"), club("2", "Little North Star Club")]
        self.assertIsNone(standard_numbers.pick_clubs("North Star", two, "Japan"))

    def test_the_name_sharing_the_most_parts_wins(self):
        players = [self.member("1", "Seung-hyun Jung", 32, "Centre-Back"),
                   self.member("2", "Sang-woo Kang", 33, "Left-Back"),
                   self.member("3", "Gyu-sung Lee", 32, "Central Midfield")]
        self.assertEqual(self.find("Lee Gyu-Seong", players, 32, "CMF"), "3")

    def test_common_name_parts_do_not_make_a_candidate(self):
        players = [self.member("1", "Abdel Rahman Al-Talalga", 23, "Goalkeeper"),
                   self.member("2", "Ahmad Abd Rabbo", 23, "Left-Back")]
        self.assertEqual(self.find("Abd.Rahman Altalalga", players, 23, "GK"), "1")
        self.assertIsNone(self.find("Ahmad Zero", [self.member("3", "Ahmad Al Ahmad", 24, "Goalkeeper")], 24, "RB"))

    def test_article_joined_to_the_name_is_the_same_name(self):
        players = [self.member("1", "Abdulsalam Al-Shukaili", 30, "Centre-Forward"),
                   self.member("2", "Omar Al-Malki", 32, "Centre-Forward")]
        self.assertEqual(self.find("Abd Salam Alshukaili", players, 31, "CF"), "1")

    def test_gh_and_g_spell_the_same_sound(self):
        players = [self.member("1", "Mohamed El Garably", 27, "Goalkeeper"),
                   self.member("2", "Mohammed Abdulhakeem", 26, "Goalkeeper")]
        self.assertEqual(self.find("Mohammad Al Gharably", players, 27, "GK"), "1")

    def lookup(self, players, age=28, pos="GK"):
        card = {"id": "16896535", "name": "Chen Wei", "pos": pos, "ovr": 66}
        ages = {"589939": 29, **{p["pid"]: p["age"] for p in players}}

        class Session:
            conn = p = None

            async def page(self):
                return None

        async def nothing(*args, **kwargs):
            return []

        async def no_id(*args, **kwargs):
            return None

        async def namesake(session, card, club, label, tried, rejected, errors=None, club_only=False):
            return None if club_only else ("589939", "ESPN search -> Hung-Wei Chen, Taichung Futuro", False)

        async def find_club(session, wanted, errors, label):
            return {"id": "27190", "name": "Shanghai Port"}

        async def squad_players(session, team):
            return players

        def club_of(pid):
            return {"club": "Taichung Futuro" if pid == "589939" else "Shanghai Port", "profile": True}

        with ExitStack() as stack:
            for name, value in {
                "national_roster": nothing, "pesdb_candidates": lambda *args: [], "quick_search": nothing,
                "get_transfermarkt_id": no_id, "name_club_search": namesake, "find_club": find_club,
                "squad_players": squad_players, "cached_tm_club": club_of, "club_entry": club_of,
                "card_club": lambda card: "Shanghai Port FC", "card_identity": lambda card: (age, 188),
                "card_fp": lambda card, fetch=True: None, "is_national_card": lambda card: False,
                "identity_facts": lambda card, pid: (abs(age - ages[pid]) <= 1, "facts", None),
                "record_identity": lambda *args: "",
            }.items():
                stack.enter_context(mock.patch.object(standard_numbers, name, value))
            stack.enter_context(mock.patch.object(standard_numbers.efhub, "load_cache", lambda: {}))
            return asyncio.run(standard_numbers.find_tm_id(Session(), "china-pr", card))[0]

    def test_the_squad_page_of_the_cards_club_beats_a_namesake_elsewhere(self):
        self.assertEqual(self.lookup([self.member("363795", "Wei Chen", 28, "Goalkeeper")]), "363795")

    def test_a_replaced_player_takes_his_club_vote_with_him(self):
        votes = {"Shanghai Port FC": [{"tm": "589939", "cards": ["16896535"], "clubs": ["Taichung Futuro"]},
                                      {"tm": "7", "cards": ["1"], "clubs": ["Shanghai Port"]}]}
        store = {}
        with mock.patch.object(clubs, "_load_candidates", lambda: {k: [dict(p) for p in v] for k, v in votes.items()}), \
                mock.patch.object(clubs, "_write_candidates", store.update):
            self.lookup([self.member("1", "Wei Liu", 28, "Goalkeeper")])
            self.assertEqual(store, {})
            self.lookup([self.member("363795", "Wei Chen", 28, "Goalkeeper")])
        self.assertEqual(store, {"Shanghai Port FC": votes["Shanghai Port FC"][1:]})

    def test_only_the_same_name_and_age_at_the_club_replace_the_player_found(self):
        self.assertEqual(self.lookup([self.member("1", "Wei Liu", 28, "Goalkeeper")]), "589939")
        self.assertEqual(self.lookup([self.member("1", "Wei Chen", 21, "Goalkeeper")]), "589939")
        self.assertEqual(self.lookup([self.member("1", "Wei Chen", 28, "Centre-Back")]), "589939")

    def test_a_goalkeeper_is_never_an_outfield_player(self):
        players = [self.member("1", "Zhen Wei", 29, "Centre-Back"), self.member("2", "Wei Chen", 28, "Goalkeeper")]
        self.assertEqual(self.find("Chen Wei", players, 28, "GK"), "2")
        self.assertIsNone(self.find("Chen Wei", players[:1], 28, "GK"))
        self.assertIsNone(self.find("Mohamed Koné", [self.member("3", "Mohamed Koné", 24, "Goalkeeper")], 24, "DMF"))

    def test_the_national_squad_page_keeps_goalkeepers_apart(self):
        roster = [{"pid": "1", "name": "Zhen Wei", "born": "1997-02-12", "pos": "Centre-Back"}]
        fp = {"age": 29, "year": 2026}
        self.assertIsNone(standard_numbers.roster_by_name(["zhen wei"], roster, fp, "GK"))
        self.assertEqual(standard_numbers.roster_by_name(["zhen wei"], roster, fp, "CB")[0], "1")

    def test_a_known_position_rejects_a_candidate_in_every_search(self):
        card = {"id": "1", "name": "Mohamed Ali", "pos": "GK"}
        with mock.patch.dict(standard_numbers.SQUAD_POSITIONS, {"7": "Central Midfield"}), \
                mock.patch.object(standard_numbers, "saved_page_positions", lambda: {"8": "Goalkeeper", "9": "Attack"}), \
                mock.patch.object(standard_numbers, "club_entry", lambda pid: None), \
                mock.patch.object(standard_numbers, "identity_facts", lambda card, pid: (True, "age 28 = 28", None)), \
                mock.patch.object(standard_numbers, "club_compare", lambda *args: (True, "same club")):
            midfielder = standard_numbers.judge(card, "Al Wasl FC", "7", "Al-Wasl SC", record=False)
            keeper = standard_numbers.judge(card, "Al Wasl FC", "8", "Al-Wasl SC", record=False)
            forward = standard_numbers.judge(card, "Al Wasl FC", "9", "Al-Wasl SC", record=False)
        self.assertFalse(midfielder["ok"])
        self.assertIn("position conflict", midfielder["ev"])
        self.assertTrue(keeper["ok"])
        self.assertFalse(forward["ok"])

    def test_same_name_club_and_position_outweigh_the_age(self):
        players = [self.member("1", "Mohammed Kareem", 28, "Goalkeeper"),
                   self.member("2", "Jalal Hassan", 33, "Goalkeeper")]
        self.assertEqual(self.find("Mohammad Kareem", players, 33, "GK"), "1")
        self.assertIsNone(self.find("Mohammad Kareem", players, 33, "CF"))

    def test_a_namesake_of_the_right_age_comes_before_one_of_another_age(self):
        players = [self.member("1", "Mohammed Kareem", 28, "Goalkeeper"),
                   self.member("2", "Mohammed Kareem", 33, "Goalkeeper")]
        self.assertEqual(self.find("Mohammad Kareem", players, 33, "GK"), "2")


class SquadPageNameCheckTest(unittest.TestCase):
    def check(self, card_name, tm_name, card_club_name, tm):
        person = {**player("1", tm_name, 29, pos="Centre-Back", height=188), "pos": "Defensive Midfield"}

        async def national_roster(session, country):
            return [person]

        async def fingerprint_check(session, card, pid):
            club_ok = card_club_name == tm
            return {"ok": club_ok, "age": True, "club": club_ok, "tie": None, "ev": f"{card_club_name} / {tm}"}

        card = {"id": "1", "name": card_name, "pos": "DMF", "ovr": 67}
        with mock.patch.object(standard_numbers, "national_roster", national_roster), \
                mock.patch.object(standard_numbers, "fingerprint_check", fingerprint_check):
            return asyncio.run(standard_numbers.roster_name_check(None, "brazil", card, "1",
                                                                  fingerprint(29, "DMF", 187)))[0]

    def test_a_single_name_needs_the_same_club(self):
        self.assertFalse(self.check("Murilo Souza", "Murilo", "Sukhothai FC", "Palmeiras"))
        self.assertTrue(self.check("Murilo Souza", "Murilo", "Palmeiras", "Palmeiras"))

    def test_a_full_name_may_have_changed_club(self):
        self.assertTrue(self.check("Murilo Souza", "Murilo Souza", "Sukhothai FC", "Palmeiras"))


class OverrideNamesakeTest(unittest.TestCase):
    def clash(self, club, same_club, tm_age, tm_height, tm_pos="Left-Back"):
        card = {"id": "1", "name": "Juan Mosquera", "pos": "LB", "ovr": 69}

        async def tm_club(playwright, pid):
            return "Portland Timbers"

        with mock.patch.object(standard_numbers, "tm_club", tm_club), \
                mock.patch.object(standard_numbers, "card_club", lambda card: club), \
                mock.patch.object(standard_numbers, "club_compare", lambda *args: (same_club, "clubs")), \
                mock.patch.object(standard_numbers, "card_identity", lambda card: (24, 187)), \
                mock.patch.object(standard_numbers, "known_position", lambda pid: tm_pos), \
                mock.patch.object(standard_numbers, "cached_tm_club",
                                  lambda pid: {"profile": True, "age": tm_age, "height": tm_height}):
            return asyncio.run(standard_numbers.override_namesake(mock.Mock(), card, "659826"))

    def test_another_club_with_another_age_or_height_is_a_namesake(self):
        self.assertIn("identity mismatch", self.clash("Bucaramanga AV", False, 24, 180))
        self.assertIn("identity mismatch", self.clash("Bucaramanga AV", False, 30, 187))

    def test_an_override_survives_one_difference(self):
        self.assertIsNone(self.clash("Bucaramanga AV", False, 24, 186))
        self.assertIsNone(self.clash("Portland Timbers", True, 30, 180))
        self.assertIsNone(self.clash("", None, 30, 180))

    def test_a_goalkeeper_override_is_not_used_for_an_outfield_card(self):
        self.assertIn("position conflict", self.clash("Portland Timbers", True, 24, 187, "Goalkeeper"))

    def test_the_search_goes_on_without_a_namesake(self):
        async def namesake(session, card, pid):
            return "identity mismatch (659826): another player"

        card = {"id": "1", "name": "Juan Mosquera", "pos": "LB", "ovr": 69}
        with mock.patch.object(standard_numbers, "resolve_override", lambda *args: ("659826", "manual override")), \
                mock.patch.object(efhub, "data_only", lambda entry: True), \
                mock.patch.object(standard_numbers, "override_namesake", namesake):
            found = asyncio.run(standard_numbers.find_tm_id(mock.Mock(), "colombia", card, ["juan mosquera"]))
        self.assertIsNone(found[0])


class FindPlayerTest(unittest.TestCase):
    def find(self, club, roster, quick=(), age=31, name="Chicco Molefe", tm_height=None):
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
                mock.patch.object(standard_numbers, "tm_profile_sync", lambda pid: {"height": tm_height}), \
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

    def test_another_age_and_another_height_are_another_person(self):
        quick = [{"pid": "7", "name": "Chicco Molefe", "club": "Gaborone United", "age": 37}]
        self.assertIsNone(self.find("Gaborone United", [], quick, tm_height=184)[0])
        self.assertEqual(self.find("Gaborone United", [], quick, tm_height=178)[0], "7")

    def test_a_namesake_of_the_right_age_at_the_club_comes_first(self):
        quick = [{"pid": "7", "name": "Chicco Molefe", "club": "Gaborone United", "age": 55},
                 {"pid": "8", "name": "Chicco Molefe", "club": "Gaborone United", "age": 31}]
        self.assertEqual(self.find("Gaborone United", [], quick)[0], "8")

    def test_dpmm_is_the_brunei_club(self):
        self.assertTrue(clubs.same_club("DPMM FC", "Brunei DPMM FC"))


if __name__ == "__main__":
    unittest.main()
