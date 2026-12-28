import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import update_ranking


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class RankingReleaseTests(unittest.TestCase):
    def test_due_only_once_the_release_date_has_come(self):
        saved = {"next_update": "2027-03-31T12:00:00+00:00"}
        self.assertFalse(update_ranking.is_due(saved, at("2027-03-31T11:20")))
        self.assertTrue(update_ranking.is_due(saved, at("2027-03-31T12:20")))
        self.assertTrue(update_ranking.is_due({}, at("2027-01-01T00:00")))

    def test_moved_release_date_is_saved_without_a_new_ranking(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ranking.json"
            path.write_text(json.dumps({"ranking_date": "2026-11-25", "countries": [],
                                        "next_update": "2027-03-31T12:00:00+00:00"}), encoding="utf-8")
            outputs = []
            with mock.patch.object(update_ranking, "RANKING_PATH", path), \
                    mock.patch.object(update_ranking, "set_github_output", outputs.append), \
                    mock.patch.object(update_ranking, "latest_schedule",
                                      return_value=("2026-11-25", "id", at("2027-04-02T12:00"))), \
                    mock.patch("builtins.print"):
                update_ranking.main()
                update_ranking.main()
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["next_update"], "2027-04-02T12:00:00+00:00")
        self.assertEqual([o["updated"] for o in outputs], ["false", "false"])


if __name__ == "__main__":
    unittest.main()
