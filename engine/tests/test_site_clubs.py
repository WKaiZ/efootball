import json
import os
import tempfile
import unittest
from datetime import date
from unittest import mock

import card_release
import cardfetch
import clubs
import efhub
import efootball_build as build
import siteclubs
import tmfetch

TODAY = date(2026, 12, 13)


def player(pid, club):
    return {"id": pid, "clubAssignments": [{"clubId": "3556", "type": "nationalTeam"},
                                           {"clubId": club, "type": "current"}]}


class SiteClubsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "clubs.json")

    def refresh(self, pids, answers, **kwargs):
        with mock.patch.object(tmfetch, "api_json", side_effect=answers) as api:
            cache = siteclubs.refresh(pids, TODAY, lambda text: None, path=self.path, **kwargs)
        return cache, [call.args[0] for call in api.call_args_list]

    def test_uses_the_current_club_and_not_the_national_team(self):
        cache, calls = self.refresh(["1", "2"], [
            [player("1", "5"), player("2", "123")],
            [{"id": "5", "name": "AC Milan"}, {"id": "123", "name": "Retired"}],
        ])
        self.assertEqual(calls, ["/players?ids%5B%5D=1&ids%5B%5D=2", "/clubs?ids%5B%5D=5&ids%5B%5D=123"])
        self.assertEqual(siteclubs.club_of(cache, "1"), "5")
        self.assertIsNone(siteclubs.club_of(cache, "2"))
        self.assertIsNone(siteclubs.club_of(cache, "99"))

    def test_saved_clubs_are_not_asked_for_again(self):
        self.refresh(["1"], [[player("1", "5")], [{"id": "5", "name": "AC Milan"}]])
        cache, calls = self.refresh(["1"], [])
        self.assertEqual(calls, [])
        self.assertEqual(siteclubs.club_of(cache, "1"), "5")

    def test_blocked_lookup_keeps_the_saved_clubs(self):
        self.refresh(["1"], [[player("1", "5")], [{"id": "5", "name": "AC Milan"}]])
        cache, _ = self.refresh(["1", "2"], [tmfetch.Blocked("no answer")])
        self.assertEqual(siteclubs.club_of(cache, "1"), "5")
        self.assertNotIn("2", cache["players"])
        self.assertEqual(siteclubs.load(self.path), cache)

    def test_new_players_come_first_then_the_oldest(self):
        players = {"1": ["5", "2026-11-20"], "2": ["5", "2026-11-01"], "3": ["5", "2026-12-12"]}
        self.assertEqual(siteclubs.due(["1", "2", "3", "4"], players, TODAY), ["4", "2", "1"])
        self.assertEqual(siteclubs.due(["1", "2", "3", "4"], players, TODAY, 2), ["4", "2"])


NAMES = {"5": "AC Milan", "46": "Inter Milan", "148": "Tottenham Hotspur", "69261": "Inter Miami CF", "399": "Leeds United",
         "8001": "Leeds United U21", "13": "Atlético de Madrid", "123": "Retired"}


def card_page(*cards, nation=146):
    flight = json.dumps([{"id": card, "name": "Player", "countryId": nation, "team": team, "position": "CF"}
                         for card, team in cards],
                        separators=(",", ":"))
    return f"<script>self.__next_f.push([1,{json.dumps(flight)}])</script>"


class CardClubsTest(unittest.TestCase):
    def club(self, card_club, current, others=()):
        rows = [(card_club, current), *others]
        with mock.patch.object(clubs, "aliases", lambda: {"miami bp": "Inter Miami CF"}):
            ids, names = siteclubs.resolve(rows, {"Argentina", "Korea Republic"}, NAMES)
        return ids[0], names.get(ids[0])

    def test_the_club_on_the_card_wins_over_the_current_club(self):
        self.assertEqual(self.club("AC Milan", "46"), ("5", "AC Milan"))
        self.assertEqual(self.club("AC Milan", None), ("5", "AC Milan"))

    def test_a_card_without_a_club_uses_the_current_club(self):
        for card_club in (None, "", "Dream Team"):
            self.assertEqual(self.club(card_club, "46"), ("46", "Inter Milan"))

    def test_a_national_team_card_uses_the_current_club(self):
        self.assertEqual(self.club("Argentina", "69261"), ("69261", "Inter Miami CF"))
        self.assertEqual(self.club("Argentina", None), (None, None))

    def test_made_up_names_show_the_real_club(self):
        self.assertEqual(self.club("Miami BP", None), ("69261", "Inter Miami CF"))
        self.assertEqual(self.club("Leeds W", "8001", [("Leeds W", "399")]), ("399", "Leeds United"))
        self.assertEqual(self.club("Madrid Rosas RB", "13", [("Madrid Rosas RB", "13")]), ("13", "Atlético de Madrid"))

    def test_an_alias_to_the_second_team_still_shows_the_first_team(self):
        names = {"368": "Sevilla FC", "8519": "Sevilla Atlético"}
        with mock.patch.object(clubs, "aliases", lambda: {"sevilla nervion br": "Sevilla Atlético"}):
            ids, _ = siteclubs.resolve([("Sevilla Nervion BR", i) for i in ("368", "368", "8519")], set(), names)
        self.assertEqual(set(ids), {"368"})

    def test_an_unmatched_club_keeps_its_own_name(self):
        self.assertEqual(self.club("Caxias do Sul VB", "5"), ("game-caxias-do-sul-vb", "Caxias do Sul VB"))

    def test_highlight_cards_are_only_looked_up_without_a_listed_club(self):
        check = siteclubs.cards_to_check
        self.assertEqual(check([("7", "Highlight"), ("1", "Standard")], "5", {"1"}), [])
        self.assertEqual(check([("7", "Highlight")], None, {}), ["7"])
        for kind in ("Epic", "BigTime", "Showtime"):
            self.assertEqual(check([("7", kind), ("8", "Highlight"), ("1", "Standard")], "5", {"1"}), ["7", "8"])

    def test_one_page_answers_for_all_cards_of_a_player(self):
        cache = {"clubs": {}, "players": {}, "cards": {"9": "Arsenal FC"}, "nations": {}, "released": {}, "past": {}}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                efhub, "_fetch", side_effect=[card_page(("7", "FC Barcelona"), ("8", "Argentina"), ("99", "PSG"))]) as fetch:
            siteclubs.refresh_cards([["7", "8"], ["9"]], lambda text: None, cache, path=os.path.join(folder, "c.json"))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(cache["cards"], {"9": "Arsenal FC", "7": "FC Barcelona", "8": "Argentina"})

    def test_the_nation_of_a_reserve_card_is_read_from_the_same_page(self):
        cache = {"clubs": {}, "players": {}, "cards": {"7": "RC Lens"}, "nations": {}, "released": {}, "past": {}}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(siteclubs, "nations_by_id", lambda log: {"208": "france"}), \
                mock.patch.object(efhub, "_fetch", side_effect=[card_page(("7", "RC Lens"), nation=208)]) as fetch:
            for _build in range(2):
                siteclubs.refresh_cards([["7"]], lambda text: None, cache, path=os.path.join(folder, "c.json"),
                                        need_nation={"7"})
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(cache["nations"], {"7": "france"})


def move(day, source, target):
    return {"details": {"date": f"{day}T00:00:00+02:00"}, "transferSource": {"clubId": source},
            "transferDestination": {"clubId": target}}


GULLIT = {"history": {"terminated": [move("1994-07-01", "5", "1038"), move("1987-07-01", "383", "5"),
                                     move("1985-07-01", "234", "383")]}}


class PastClubTest(unittest.TestCase):
    def test_reads_the_date_from_the_pack_name(self):
        for pack, day in (("Netherlands 1988", date(1988, 6, 15)), ("Big Time Belgium 14 Jul '18", date(2018, 7, 14)),
                          ("Big Time FC Barcelona 18 Apr '07", date(2007, 4, 18)), ("Chelsea B 16-17", date(2017, 1, 1)),
                          ("Italy 98-99", date(1999, 1, 1)), ("Milan 99-00", date(2000, 1, 1)), ("Legends", None)):
            self.assertEqual(siteclubs.pack_date(pack, TODAY), day, pack)

    def test_finds_the_club_at_that_time(self):
        self.assertEqual(siteclubs.club_at(GULLIT, date(1988, 6, 15)), "5")
        self.assertEqual(siteclubs.club_at(GULLIT, date(1987, 6, 15)), "383")
        self.assertEqual(siteclubs.club_at(GULLIT, date(1980, 6, 15)), "234")
        self.assertEqual(siteclubs.club_at({}, date(1980, 6, 15)), "")

    def test_saves_the_club_for_the_card(self):
        cache = {"clubs": {"5": "AC Milan"}, "players": {}, "cards": {}, "nations": {}, "released": {}, "past": {"8": ["Old", ""]}}
        page = ("<html><title>Ruud Gullit - Epic (Netherlands 1988) | pesdb.net</title>\n"
                '<meta name="twitter:title" content="Ruud Gullit - Epic (Netherlands 1988) | pesdb.net">\n</html>')
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(cardfetch, "_pace", lambda seconds: None), \
                mock.patch.object(cardfetch, "_fetch", side_effect=[page]), \
                mock.patch.object(tmfetch, "api_json", side_effect=[GULLIT]):
            siteclubs.refresh_past([("7", "100"), ("8", "100")], TODAY, lambda text: None, cache,
                                   path=os.path.join(folder, "c.json"))
        self.assertEqual(cache["past"]["7"], ["Netherlands 1988", "5"])
        self.assertEqual(siteclubs.past_club(cache, "7"), "5")
        self.assertIsNone(siteclubs.past_club(cache, "8"))

    def released(self, rows, clubs_at_release):
        cache = {"clubs": {}, "players": {}, "cards": {}, "nations": {}, "released": {}, "past": {}}
        names = {"281": {"name": "Manchester City", "country": 189}, "515": {"name": "Without Club", "country": 0}}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(card_release.Releases, "load_clubs", lambda self, ids: None), \
                mock.patch.object(card_release.Releases, "main", lambda self, club: club), \
                mock.patch.object(card_release.Releases, "moves", lambda self, pid: []), \
                mock.patch.object(card_release.Releases, "club", lambda self, club: names[club]), \
                mock.patch.object(card_release.Releases, "released_club", side_effect=clubs_at_release) as asked:
            for _build in range(2):
                siteclubs.refresh_released(rows, TODAY, lambda text: None, cache, path=os.path.join(folder, "c.json"))
        return cache, asked.call_count

    def test_the_club_at_release_is_found_once(self):
        rows = [{"card": card, "pid": "357565", "name": "Rodri", "pos": "DMF", "current": "131"} for card in ("7", "8")]
        cache, asked = self.released(rows, ["281", "515"])
        self.assertEqual((cache["released"], asked), ({"7": "281", "8": ""}, 2))
        self.assertEqual(siteclubs.released_club(cache, "7"), "281")
        self.assertIsNone(siteclubs.released_club(cache, "8"))

    def test_a_card_without_a_release_date_is_tried_again(self):
        rows = [{"card": "7", "pid": "357565", "name": "Rodri", "pos": "DMF", "current": "131"}]
        cache, asked = self.released(rows, [card_release.Unknown("release date not found on pesdb"), "281"])
        self.assertEqual((cache["released"], asked), ({"7": "281"}, 2))


class NationCardTest(unittest.TestCase):
    def club(self, card_type, released=None, past=None, current="131", on_card="Spain"):
        names = {"131": "FC Barcelona", "281": "Manchester City", "583": "Paris Saint-Germain"}
        cache = {"clubs": names, "players": {"357565": [current, "2026-12-13"]}, "cards": {"7": on_card}, "nations": {},
                 "released": {} if released is None else {"7": released}, "past": {"7": ["Spain 2026", past]} if past else {}}
        pool = [{"name": "Rodri", "tm_id": "357565", "rows": [["DMF", 100.1, card_type, "DMF", "", False]]}]
        with mock.patch.object(build.cachedb, "efhub_all", lambda: {}), \
                mock.patch.object(siteclubs, "refresh_cards"), \
                mock.patch.object(siteclubs, "refresh_past"), \
                mock.patch.object(siteclubs, "refresh_released") as release_asked:
            build.add_card_clubs({"spain": pool}, lambda *row: "7", cache, TODAY, lambda *row: {"card": "7"})
        return pool[0]["clubs"][0], len(release_asked.call_args.args[0])

    def test_a_showtime_card_shows_the_club_at_release(self):
        self.assertEqual(self.club("Showtime", released="281"), ("281", 1))
        self.assertEqual(self.club("Showtime", released="281", past="583"), ("281", 1))

    def test_a_big_time_card_shows_the_club_on_its_date(self):
        self.assertEqual(self.club("BigTime", released="281", past="583"), ("583", 0))

    def test_an_epic_card_only_uses_its_pack_when_the_player_has_no_club(self):
        self.assertEqual(self.club("Epic", past="583"), ("131", 0))
        self.assertEqual(self.club("Epic", past="583", current=""), ("583", 0))

    def test_a_big_time_card_without_a_date_shows_the_club_at_release(self):
        self.assertEqual(self.club("BigTime", released="281"), ("281", 1))

    def test_without_a_club_at_release_the_pack_decides(self):
        self.assertEqual(self.club("Showtime", released="", past="583"), ("583", 1))
        self.assertIsNone(self.club("Showtime", released="")[0])

    def test_the_current_club_is_shown_until_the_card_is_looked_up(self):
        self.assertEqual(self.club("Showtime"), ("131", 1))

    def test_the_club_on_the_card_always_wins(self):
        self.assertEqual(self.club("BigTime", released="281", past="583", on_card="FC Barcelona"), ("131", 0))


if __name__ == "__main__":
    unittest.main()
