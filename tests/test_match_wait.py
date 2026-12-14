import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

import fetch_next_matches


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


class NextDueTest(unittest.TestCase):
    def setUp(self):
        self.schedule = {"usa": ["2026-12-13T20:30Z", "2027-03-26T02:15Z"], "jamaica": ["2026-12-13T20:30Z"],
                         "wales": ["2026-12-13T21:45Z"], "malta": []}

        def get(kind, slug):
            dates = self.schedule.get(slug)
            return dates and {"next": [{"id": "1", "date": d, "name": ""} for d in dates]}

        for patch in (mock.patch.object(fetch_next_matches.cachedb, "get", get),
                      mock.patch.object(fetch_next_matches, "populated_nations", lambda: list(self.schedule))):
            patch.start()
            self.addCleanup(patch.stop)

    def due(self, since, now=None):
        return fetch_next_matches.next_due(list(self.schedule), since, now or since)

    def test_the_first_match_to_become_due_is_waited_for(self):
        self.assertEqual(self.due(at(13, 22, 55)), at(13, 23, 30))
        self.assertEqual(self.due(at(13, 6, 53)), at(13, 23, 30))

    def test_a_match_already_checked_is_not_waited_for_again(self):
        self.assertEqual(self.due(at(13, 23, 31)), at(14, 0, 45))
        self.assertIsNone(self.due(at(14, 0, 46)))

    def test_a_match_that_became_due_during_a_long_refetch_is_not_lost(self):
        self.assertEqual(self.due(at(13, 23, 31), at(14, 2)), at(14, 0, 45))

    def test_a_match_days_away_is_left_to_the_hourly_schedule(self):
        self.assertIsNone(self.due(at(12, 12)))

    def test_every_hop_moves_on_until_nothing_is_left(self):
        now, hops = at(13, 0), []
        while (target := self.due(now)) is not None:
            hops.append(target)
            now = target + timedelta(minutes=1)
            self.assertLess(len(hops), 5)
        self.assertEqual(hops, [at(13, 23, 30), at(14, 0, 45)])

    def test_the_command_prints_the_time_to_wake_or_nothing(self):
        for since, expected in ((at(13, 22, 55), str(int(at(13, 23, 31).timestamp()))), (at(14, 0, 46), "")):
            out = io.StringIO()
            with mock.patch.object(fetch_next_matches, "datetime", wraps=datetime) as clock, redirect_stdout(out):
                clock.now.return_value = since
                self.assertEqual(fetch_next_matches.main(["--next-due", str(int(since.timestamp()))]), 0)
            self.assertEqual(out.getvalue().strip(), expected)


if __name__ == "__main__":
    unittest.main()
