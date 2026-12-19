import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest import mock

from common.db import create_tables
from jersey_fetch import run as fetch_run
from jersey_fetch import storage
from jersey_fetch.espn import espn_seed_entry
from jersey_fetch.names import normalize_name
import reserve
import standard_numbers
from standard import search as search_module
from standard import write
from tests.test_standard_search import SearchCase


def match(*squad):
    roster = [{"aliases": {normalize_name(name)}, "jersey": jersey, "role": role, "athlete_id": None}
              for name, jersey, role in squad]
    return {"event_id": "1", "country": "Testland", "date": "2026-12-13", "season": "2026", "roster": roster}


def rows(conn, pid):
    return conn.execute("SELECT idx, season, country, number FROM jersey WHERE player_id = ? ORDER BY idx",
                        (pid,)).fetchall()


class AddedCardTest(SearchCase):
    def search_with(self, latest, numbers=(9, 19)):
        self.person("star", "Star Nine", list(numbers))
        self.world.card(9010, "Star Nine", "CF", 85.0, "star", list(numbers))
        self.install()
        with mock.patch.object(search_module.lineup, "latest_lineup", return_value=latest), \
                mock.patch.object(search_module.lineup, "alt_names",
                                  lambda country, keys, pids=None, extra=None: {k: set() for k in keys}), \
                mock.patch.object(search_module.lineup, "evidence", lambda *args, **kwargs: None):
            search = self.start()
            return search, search.run()

    def test_added_recent_player_gets_the_espn_number_first(self):
        search, result = self.search_with(match(("Star Nine", 10, "F")))
        planned = result["planned"][0]
        self.assertTrue(planned["recent"])
        self.assertEqual((planned["seed"]["season"], planned["seed"]["number"]), ("2026", 10))
        self.assertEqual([r[3] for r in rows(search.conn, "star")], [10, 9, 19])
        self.assertEqual(rows(search.conn, "star")[0], (0, "2026", "Testland", 10))

    def test_added_player_outside_the_latest_squad_keeps_the_transfermarkt_numbers(self):
        search, result = self.search_with(match(("Somebody Else", 10, "F")))
        self.assertFalse(result["planned"][0]["recent"])
        self.assertIsNone(result["planned"][0]["seed"])
        self.assertEqual([r[3] for r in rows(search.conn, "star")], [9, 19])

    def test_a_squad_player_without_an_espn_number_is_recent_with_the_transfermarkt_numbers(self):
        search, result = self.search_with(match(("Star Nine", None, "F")))
        self.assertTrue(result["planned"][0]["recent"])
        self.assertIsNone(result["planned"][0]["seed"])
        self.assertEqual([r[3] for r in rows(search.conn, "star")], [9, 19])


class SeedJerseyTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        create_tables(self.conn)
        self.conn.execute("INSERT INTO players (player_id, name) VALUES ('1', 'Star Nine')")
        self.conn.executemany("INSERT INTO jersey (player_id, idx, season, country, number) VALUES ('1', ?, ?, ?, ?)",
                              [(0, "2026", "Testland", 7), (1, "26/27", "Testland", 9), (2, "25/26", "Testland", 19)])

    def test_a_new_number_replaces_the_one_of_an_older_match(self):
        seed = espn_seed_entry(match(), 10)
        self.assertTrue(storage.seed_jersey(self.conn, "1", seed, "Testland"))
        self.assertEqual([r[1:] for r in rows(self.conn, "1")],
                         [("2026", "Testland", 10), ("26/27", "Testland", 9), ("25/26", "Testland", 19)])
        self.assertFalse(storage.seed_jersey(self.conn, "1", seed, "Testland"))

    def test_the_same_number_is_still_seeded_on_top(self):
        storage.seed_jersey(self.conn, "1", espn_seed_entry(match(), 9), "Testland")
        self.assertEqual([r[3] for r in rows(self.conn, "1")], [9, 9, 19])


class DiskCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.db = os.path.join(folder.name, "pes.db")
        with closing(sqlite3.connect(self.db)) as conn:
            create_tables(conn)
            for pid, name in (("1", "Star Nine"), ("2", "Old Hand")):
                conn.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (pid, name))
                conn.execute("INSERT INTO jersey (player_id, idx, season, country, number) "
                             "VALUES (?, 0, '26/27', 'Testland', 9)", (pid,))
            conn.commit()

    def numbers(self, pid):
        with closing(sqlite3.connect(self.db)) as conn:
            return [(r[1], r[3]) for r in rows(conn, pid)]


class WrittenCardTest(DiskCase):
    def test_written_rows_store_the_number_in_the_database(self):
        added = [{"tm_id": "1", "tm_name": "Star Nine", "seed": espn_seed_entry(match(), 10)},
                 {"tm_id": "2", "tm_name": "Old Hand", "seed": None}]
        shown = []
        with mock.patch.object(storage, "DB_PATH", self.db), \
                mock.patch.object(write, "country_display_name", lambda country: "Testland"):
            write.seed_numbers("testland", added, shown.append)
        self.assertEqual(self.numbers("1"), [("2026", 10), ("26/27", 9)])
        self.assertEqual(self.numbers("2"), [("26/27", 9)])
        self.assertEqual(len(shown), 1)


class Session:
    def __init__(self, *args):
        pass

    async def close(self):
        pass


class NormalRunTest(DiskCase):
    def setUp(self):
        super().setUp()
        self.taken = []
        patch = mock.patch.object(standard_numbers, "Session", Session)
        patch.start()
        self.addCleanup(patch.stop)

    def run_fetch(self, *args, jersey=10, reserves=(), called_up=None):
        path = os.path.join(self.folder, "testland.csv")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("name, position, rating, recent, card, proficient, semiproficient\n"
                     "Star Nine, CF, 75.00, false, Standard, CF,\n"
                     "Old Hand, CB, 74.00, true, Standard, CB,\n")

        class Playwright:
            async def __aenter__(self):
                return None

            async def __aexit__(self, *exc):
                return False

        async def cached(*args, **kwargs):
            return ["9"], True

        with ExitStack() as stack:
            for p in (mock.patch.object(storage, "DB_PATH", self.db),
                      mock.patch.object(fetch_run, "parse_args",
                                        lambda argv: ("testland", "--refetch" in args, None, 1, False, False)),
                      mock.patch.object(fetch_run, "players_path", lambda country: Path(path)),
                      mock.patch.object(reserve, "load", lambda: list(reserves)),
                      mock.patch.object(reserve, "call_up", mock.AsyncMock(return_value=called_up)),
                      mock.patch.object(reserve, "take_out", self.taken.extend),
                      mock.patch.object(reserve, "remember_names", lambda items: None),
                      mock.patch.object(fetch_run, "seed_espn_card_caches", lambda *a: None),
                      mock.patch.object(fetch_run, "country_display_name", lambda country: "Testland"),
                      mock.patch.object(fetch_run, "latest_lineup",
                                        lambda *a, **k: match(("Star Nine", jersey, "F"))),
                      mock.patch.object(fetch_run, "file_pids", lambda country: {}),
                      mock.patch.object(fetch_run, "alt_names", lambda *a, **k: {}),
                      mock.patch.object(fetch_run, "evidence", lambda *a, **k: None),
                      mock.patch.object(fetch_run, "async_playwright", Playwright),
                      mock.patch.object(fetch_run, "fetch_numbers_for_player", cached),
                      mock.patch("builtins.print")):
                stack.enter_context(p)
            asyncio.run(fetch_run.main())
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_a_normal_run_stores_the_number_behind_the_recent_flag(self):
        text = self.run_fetch()
        self.assertIn("Star Nine, CF, 75.00, true", text)
        self.assertIn("Old Hand, CB, 74.00, false", text)
        self.assertEqual(self.numbers("1"), [("2026", 10), ("26/27", 9)])
        self.assertEqual(self.numbers("2"), [("26/27", 9)])

    def test_no_espn_number_leaves_the_stored_numbers_alone(self):
        text = self.run_fetch(jersey=None)
        self.assertIn("Star Nine, CF, 75.00, true", text)
        self.assertEqual(self.numbers("1"), [("26/27", 9)])

    def test_a_player_with_no_stored_numbers_is_left_for_the_next_fetch(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DELETE FROM jersey WHERE player_id = '1'")
            conn.commit()
        self.run_fetch()
        self.assertEqual(self.numbers("1"), [])

    def test_a_called_up_player_is_added_with_the_espn_number(self):
        row = {"name": "Star Nine", "position": "SS", "rating": 94.0, "recent": False, "card_type": "Highlight",
               "proficient_positions": "SS", "semiproficient_positions": "CF", "line": 2}
        player = match(("Star Nine", 10, "F"))["roster"][0]
        item = {"row": row, "name": "Star Nine", "tm_name": "Star Nine", "card_name": "Star Nine", "pos": "SS",
                "rating": 94.0, "recent": True, "prof": ["SS"], "semi": ["CF"], "card_id": "1", "type": "Highlight",
                "ovr": 80, "max": 94, "tm_id": "1", "jersey": 10}
        text = self.run_fetch(reserves=[row], called_up={"items": [item], "replaced": {2}, "dropped": [],
                                                         "players": [player]})
        self.assertIn("Star Nine, SS, 94.00, true, Highlight, SS, CF\n", text)
        self.assertNotIn("Star Nine, CF", text)
        self.assertEqual(self.numbers("1"), [("2026", 10), ("26/27", 9)])
        self.assertEqual(self.taken, [row])

    def test_a_second_run_changes_nothing(self):
        self.run_fetch()
        self.run_fetch()
        self.assertEqual(self.numbers("1"), [("2026", 10), ("26/27", 9)])


if __name__ == "__main__":
    unittest.main()
