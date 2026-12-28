import tempfile
import unittest
from pathlib import Path
from unittest import mock

import update_retired_cards as rc
from common import playerfile

CLUBS = {"5": "Real Madrid", "123": "Retired", "515": "Without Club", "75": "Unknown", "4023": "---"}


def player(club, died=None):
    return {"clubAssignments": [{"type": "current", "clubId": club}] if club else [],
            "lifeDates": {"dateOfDeath": died, "isDateOfDeathUnknown": False}}


def row(card_type, line=1, pid="1", name="Ana"):
    return {"name": name, "position": "CF", "rating": 90.0, "recent": False, "card_type": card_type,
            "proficient_positions": "CF", "semiproficient_positions": "", "line": line, "pid": pid}


class RetiredCardTests(unittest.TestCase):
    def verdict(self, card_type, who):
        return rc.judge(row(card_type), who, CLUBS)

    def test_rules(self):
        for card_type, club, expected in (
            ("Showtime", "123", rc.REMOVE), ("BigTime", "123", "Epic"), ("Epic", "123", None),
            ("Showtime", "5", None), ("BigTime", "5", None), ("Epic", "5", "BigTime"),
            ("Showtime", "515", None), ("BigTime", "515", None),
        ):
            with self.subTest(card_type=card_type, club=club):
                self.assertEqual(self.verdict(card_type, player(club)), (expected, ""))

    def test_player_who_died_counts_as_retired(self):
        self.assertEqual(self.verdict("Epic", player("4023", "2020-11-25")), (None, ""))
        self.assertEqual(self.verdict("BigTime", player("5", "2026-01-01")), ("Epic", ""))

    def test_unclear_status_changes_nothing(self):
        for who in (player("75"), player("4023"), player(""), player("999"), None):
            for card_type in rc.TYPES:
                verdict, why = self.verdict(card_type, who)
                self.assertIsNone(verdict)
                self.assertTrue(why)
        self.assertIsNone(rc.judge(row("Showtime", pid=None), None, CLUBS)[0])

    def run_pool(self, folder, rows, players, step, dry_run=False):
        path = Path(folder) / "spain.csv"
        playerfile.write(path, rows)
        before, lines = path.read_bytes(), []
        with mock.patch.object(rc.nations, "players_path", return_value=path), \
                mock.patch.object(rc, "collect", return_value={"spain": rows}), \
                mock.patch.object(rc, "fetch", return_value=(players, CLUBS)), \
                mock.patch.object(rc, "step", side_effect=step), \
                mock.patch.object(rc.subprocess, "run"), \
                mock.patch.object(rc.runlock, "prune_if_idle"):
            failed = rc.run(dry_run, lines.append)
        return failed, before, path, lines

    def test_updates_the_players_file_and_leaves_other_cards(self):
        rows = [row("Showtime", 2, "1", "Ana"), row("BigTime", 3, "1", "Bea"), row("Epic", 4, "2", "Cleo"),
                row("Highlight", 5, "1", "Dina"), row("Showtime", 6, "2", "Eva")]
        players = {"1": player("123"), "2": player("5")}
        with tempfile.TemporaryDirectory() as folder:
            _failed, before, path, _lines = self.run_pool(folder, rows, players, None, dry_run=True)
            self.assertEqual(path.read_bytes(), before)
            failed, _before, path, lines = self.run_pool(folder, rows, players, None)
            self.assertEqual({r["name"]: r["card_type"] for r in playerfile.read(path)},
                             {"Bea": "Epic", "Cleo": "BigTime", "Dina": "Highlight", "Eva": "Showtime"})
        self.assertEqual(failed, 0)
        self.assertIn("1 removed, 2 changed type", lines[-1])

    def test_failed_nation_keeps_its_players_file(self):
        error = rc.subprocess.CalledProcessError(1, "load", output="bad row")
        with tempfile.TemporaryDirectory() as folder:
            failed, before, path, lines = self.run_pool(folder, [row("BigTime")], {"1": player("123")}, error)
            self.assertEqual(path.read_bytes(), before)
        self.assertEqual(failed, 1)
        self.assertIn("bad row", lines[0])

    def test_reserve_card_keeps_its_saved_player(self):
        store = {}
        card = row("BigTime")
        old, new = rc.reserve_key(card, "BigTime"), rc.reserve_key(card, "Epic")
        store[old] = {"pid": "1"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "_reserve.csv"
            with mock.patch.object(rc.nations, "RESERVE_PATH", path), \
                    mock.patch.object(rc.cachedb, "get", side_effect=lambda _s, key: store.get(key)), \
                    mock.patch.object(rc.cachedb, "put", side_effect=lambda _s, key, value: store.update({key: value})), \
                    mock.patch.object(rc.cachedb, "delete", side_effect=lambda _s, keys: [store.pop(k) for k in keys]):
                rc.apply_reserve([card], {1: "Epic"})
            self.assertEqual(playerfile.read(path)[0]["card_type"], "Epic")
        self.assertEqual(store, {new: {"pid": "1"}})


if __name__ == "__main__":
    unittest.main()
