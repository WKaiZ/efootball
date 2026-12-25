import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import fetch_next_matches
from tests.support import Roster, filler

NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


class GroupChangeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.groups = {"wales": "backup", "malta": "reserve", "guam": "reserve"}
        for nation, group in self.groups.items():
            self.draft(nation, group)
        self.waiting = {"malta"}
        for name, value in (("squad_path", lambda nation: self.folder / f"{nation}.txt"),
                            ("group_of", self.groups.get), ("select", lambda _names: list(self.groups)),
                            ("populated_nations", lambda: ["wales", "malta"]), ("full_due", lambda _now: False)):
            self.patch(fetch_next_matches, name, value)
        self.patch(fetch_next_matches.cachedb, "get", lambda _kind, _key: None)
        self.patch(fetch_next_matches.lineup, "needs_refetch", lambda nation: nation in self.waiting)

    def patch(self, target, name, value):
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def draft(self, nation, group):
        roster = Roster()
        filler(roster)
        (self.folder / f"{nation}.txt").write_text(roster.render(group), encoding="utf-8")

    def due(self, *named):
        with redirect_stdout(io.StringIO()):
            return fetch_next_matches.due(list(named), NOW)

    def test_only_nations_with_a_match_are_due_while_groups_stay(self):
        self.assertEqual(self.due(), ["malta"])

    def test_a_nation_is_due_until_it_has_the_squads_of_its_new_group(self):
        self.groups["wales"] = "challenger"
        self.assertEqual(self.due(), ["malta", "wales"])
        self.draft("wales", "challenger")
        self.assertEqual(self.due(), ["malta"])

    def test_a_nation_without_cards_is_redrafted_too(self):
        self.groups["guam"] = "backup"
        self.assertEqual(self.due(), ["malta", "guam"])

    def test_a_nation_due_for_both_reasons_is_listed_once(self):
        self.groups["malta"] = "backup"
        self.assertEqual(self.due(), ["malta"])

    def test_matches_come_first_when_there_are_too_many(self):
        self.groups["wales"] = "reserve"
        with mock.patch.object(fetch_next_matches, "MAX_DUE", 1):
            self.assertEqual(self.due(), ["malta"])

    def test_named_nations_limit_the_check(self):
        self.groups["guam"] = "backup"
        self.assertEqual(self.due("wales"), [])


if __name__ == "__main__":
    unittest.main()
