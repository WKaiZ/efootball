import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import refresh_national_caps
import squad_tactics


class RefreshNationalCapsTests(unittest.TestCase):
    def test_caps_come_only_from_the_senior_team_on_transfermarkt(self):
        country = {"id": "test", "players": [
            {"name": name, "section": "starters", "squad": "first", "tm": f"/{pid}"}
            for name, pid in (("Senior", 11), ("Old captain", 44), ("Youth only", 22), ("Not read yet", 33))]}
        careers = {"11": {"clubs": [{"club_id": "345", "games": 24, "captain": True, "state": "CURRENT_NATIONAL_PLAYER"}, {"club_id": "789", "games": 40}],
                          "born": "1990-01-02"},
                   "44": {"clubs": [{"club_id": "345", "games": 90, "captain": True, "state": "FORMER_NATIONAL_PLAYER"}]},
                   "22": {"clubs": [{"club_id": "789", "games": 40, "captain": True}]}}
        self.assertEqual(squad_tactics.senior_records(country, ({"test": {"id": "345"}}, careers)),
                         {"Senior": (24, True, "1990-01-02"), "Old captain": (90, False, None), "Youth only": (0, False, None)})
        self.assertEqual(squad_tactics.senior_records(country, ({}, careers)), {})

    def test_missing_careers_come_first_and_a_nation_run_reads_only_those(self):
        starters = {"new": False, "new recent": True, "recent": True, "old": False, "fresh": True, "no marker": False}
        careers = {"recent": {"t": "2026-12-01", "clubs": []}, "old": {"t": "2026-12-01", "clubs": []},
                   "fresh": {"t": "2026-12-20", "clubs": [{"captain": False}]},
                   "no marker": {"t": "2026-12-20", "clubs": [{"games": 3}]}}
        self.assertEqual(refresh_national_caps.due(starters, careers, date(2026, 12, 25)),
                         ["new recent", "new", "no marker", "recent", "old"])
        self.assertEqual(refresh_national_caps.due(starters, careers, date(2026, 12, 25), None),
                         ["new recent", "new", "no marker"])

    def test_birth_dates_are_added_once(self):
        store, asked = {"1": {"clubs": [], "t": "x"}, "2": {"clubs": [], "born": "1980-01-01"}}, []

        def fetch(batch):
            asked.append(batch)
            return {pid: {"lifeDates": {"dateOfBirth": "1991-05-06"}} for pid in batch}

        with mock.patch.object(refresh_national_caps.cachedb, "all_entries", return_value=store), \
                mock.patch.object(refresh_national_caps.cachedb, "put",
                                  side_effect=lambda _store, pid, entry: store.update({pid: entry})):
            for _ in range(2):
                refresh_national_caps.add_births(["1", "2", "3"], fetch)
        self.assertEqual((asked, store["1"]), ([["1"]], {"clubs": [], "t": "x", "born": "1991-05-06"}))

    def test_stops_after_three_failures_in_a_row(self):
        asked = []

        def fetch(pid):
            asked.append(pid)
            return [] if pid == "2" else None

        self.assertEqual(refresh_national_caps.refresh(list("1234567"), fetch), 1)
        self.assertEqual(asked, list("12345"))


if __name__ == "__main__":
    unittest.main()
