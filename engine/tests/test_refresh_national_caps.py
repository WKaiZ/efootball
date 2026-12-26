import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import refresh_national_caps
import squad_tactics


class RefreshNationalCapsTests(unittest.TestCase):
    def test_refresh_counts_only_matching_senior_team_and_prefers_current_players(self):
        countries = [{"id": "test", "players": [
            {"name": "Old", "section": "starters", "squad": "first", "tm": "/11"},
            {"name": "Active", "section": "starters", "squad": "first", "tm": "/22"},
        ]}]
        pools = {"test": [{"name": "Active", "recent": True}]}
        nations = {"test": {"id": "345"}}
        records = {"test": {"11": 20}}
        calls = []

        def fetch(pid):
            calls.append(pid)
            return {"history": [{"clubId": 789, "gamesPlayed": 40},
                                {"clubId": 345, "gamesPlayed": 24}]}

        today = date(2026, 12, 25)
        refresh_national_caps.refresh(countries, pools, records, nations, 1, today, fetch)
        self.assertEqual(calls, ["22"])
        self.assertEqual(records["test"], {"11": 20, "22": [24, "2026-12-25"]})
        self.assertEqual(squad_tactics.senior_caps(countries[0], (records, nations, {})), {"Old": 20, "Active": 24})

    def test_unavailable_history_preserves_known_caps(self):
        data = [{"id": "test", "players": [{"name": "Player", "section": "starters", "squad": "first", "tm": "/11"}]}]
        records = {"test": {"11": 25}}
        refresh_national_caps.refresh(data, {}, records, {"test": {"id": "12"}}, 1, date(2026, 12, 25), lambda _: None)
        self.assertEqual(records, {"test": {"11": 25}})
