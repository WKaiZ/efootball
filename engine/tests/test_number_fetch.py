import asyncio
import contextlib
import io
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from playwright.async_api import Error as PlaywrightError

import standard_numbers
from jersey_fetch import run
from jersey_fetch.names import normalize_name
from tests.support import create_tables


def numbers_page(name, *entries):
    rows = "".join(f"<tr><td>{season}</td><td></td><td>{country}</td><td>{number}</td></tr>"
                   for season, country, number in entries)
    return f'<title>{name} - Shirt numbers</title><div id="yw2" class="grid-view"><table>{rows}</table></div>'


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        create_tables(self.conn)

    def player(self, pid, name, *entries):
        self.conn.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (pid, name))
        self.conn.executemany("INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, ?, ?, ?, ?)",
                              [(pid, idx, *entry) for idx, entry in enumerate(entries)])
        self.conn.commit()

    def card(self, pid, position, country="brazil"):
        self.conn.execute("INSERT INTO game_data (country, player_id, position) VALUES (?, ?, ?)",
                          (country, pid, position))
        self.conn.commit()

    def numbers(self, pid):
        return [(r[0], r[1]) for r in self.conn.execute(
            "SELECT season, number FROM jersey WHERE player_id = ? ORDER BY idx", (pid,))]


class ScrapeTest(DatabaseCase):
    def scrape(self, *pages):
        load = mock.AsyncMock(side_effect=pages)
        self.remembered = mock.Mock()
        before = (run.load_cached_numbers_from_db, dict(standard_numbers.STATS))
        with mock.patch.object(run, "fetch_transfermarkt_rueckennummern_html", load), \
                mock.patch.object(standard_numbers, "tm_pace", mock.AsyncMock()), \
                mock.patch.object(standard_numbers, "TM_LAST", [0.0]), \
                mock.patch.object(standard_numbers, "_remember_club", self.remembered), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                return asyncio.run(standard_numbers._scrape_numbers(
                    SimpleNamespace(p=None, conn=self.conn), "Star Nine", "7", "Testland"))
            finally:
                self.shown = out.getvalue()
                self.scrapes = standard_numbers.STATS["tm_scrapes"] - before[1]["tm_scrapes"]
                self.assertIs(run.load_cached_numbers_from_db, before[0])
                load.assert_awaited_once_with(None, "https://www.transfermarkt.com/-/rueckennummern/spieler/7")

    def test_the_page_is_read_even_when_numbers_are_stored(self):
        self.player("7", "Star Nine", ("24/25", "Testland", 3))
        page = numbers_page("Star Nine", ("26/27", "Testland", 9), ("25/26", "Testland U21", 4))
        self.assertEqual(self.scrape(page), (page, False))
        self.assertEqual(self.numbers("7"), [("26/27", 9)])
        self.remembered.assert_called_once_with("7", page)
        self.assertEqual(self.scrapes, 1)

    def test_an_espn_number_stays_on_top(self):
        self.player("7", "Star Nine", ("2026", "Testland", 10), ("24/25", "Testland", 3))
        self.scrape(numbers_page("Star Nine", ("26/27", "Testland", 9)))
        self.assertEqual(self.numbers("7"), [("2026", 10), ("26/27", 9)])

    def test_a_page_that_does_not_load_changes_nothing(self):
        self.player("7", "Star Nine", ("24/25", "Testland", 3))
        self.assertEqual(self.scrape(PlaywrightError("net::ERR_ABORTED")), (None, True))
        self.assertEqual(self.numbers("7"), [("24/25", 3)])
        self.assertIn("Skipping for now", self.shown)
        self.remembered.assert_not_called()
        self.assertEqual(self.scrapes, 1)

    def test_other_errors_are_not_hidden(self):
        with self.assertRaises(RuntimeError):
            self.scrape(RuntimeError("bug"))

    def test_a_bot_check_is_returned_and_teaches_no_club(self):
        page = "<html>Human Verification awswaf</html>"
        self.assertEqual(self.scrape(page), (page, False))
        self.assertEqual(self.numbers("7"), [])
        self.remembered.assert_not_called()


class PlayerLookupTest(DatabaseCase):
    def seed(self, *rows, row_ids=None):
        seed = {"season": "2026", "country": "Brazil", "number": "10", "source": "espn"}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            run.seed_recent_numbers_into_db(
                self.conn, "brazil", "Brazil", [{"name": name, "position": position} for name, position in rows],
                {normalize_name(name): seed for name, _position in rows}, row_ids=row_ids)
        seeded = [r[0] for r in self.conn.execute("SELECT player_id FROM jersey WHERE number = 10 ORDER BY player_id")]
        return seeded, out.getvalue()

    def test_an_override_comes_before_everything_else(self):
        self.player("1", "Sávio")
        self.card("1", "LWF")
        self.assertEqual(self.seed(("Sávio", "LWF"), row_ids={("savio", "LWF"): "2"})[0], ["743591"])

    def test_a_row_resolved_in_this_run_comes_before_the_database(self):
        self.player("1", "Star Nine")
        self.card("1", "CF")
        self.assertEqual(self.seed(("Star Nine", "CF"), row_ids={("star nine", "CF"): "2"})[0], ["2"])

    def test_a_row_marked_as_waiting_is_skipped_without_a_message(self):
        self.player("1", "Star Nine")
        self.assertEqual(self.seed(("Star Nine", "CF"), row_ids={("star nine", "CF"): None}), ([], ""))

    def test_namesakes_are_told_apart_by_position(self):
        self.player("1", "Star Nine")
        self.player("2", "Star Nine")
        self.card("2", "CF")
        self.assertEqual(self.seed(("Star Nine", "CF"))[0], ["2"])

    def test_a_name_only_one_player_has_is_enough(self):
        self.player("1", "Star Nine")
        self.assertEqual(self.seed(("Star Nine", "CF"))[0], ["1"])

    def test_a_new_position_of_a_known_player_uses_the_same_player(self):
        self.player("1", "Star Nine")
        self.card("1", "CF")
        self.assertEqual(self.seed(("Star Nine", "SS"), ("Star Nine", "CF"))[0], ["1"])

    def test_a_name_shared_by_two_players_is_not_guessed(self):
        self.player("1", "Star Nine")
        self.player("2", "Star Nine")
        self.card("1", "CF")
        self.card("2", "GK")
        seeded, shown = self.seed(("Star Nine", "CF"), ("Star Nine", "GK"), ("Star Nine", "LB"))
        self.assertEqual(seeded, ["1", "2"])
        self.assertIn("skipped Star Nine (LB)", shown)


if __name__ == "__main__":
    unittest.main()
