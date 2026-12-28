import unittest
from unittest import mock

import transfer_window as tw
from card_release import Unknown

WINTER = {"ENG": [["2027-01-01", "2027-02-01"]], "ESP": [["2027-01-02", "2027-02-01"]],
          "GER": [["2027-01-01", "2027-02-01"]], "ITA": [["2026-12-28", "2027-02-01"]],
          "FRA": [["2027-01-01", "2027-02-01"]]}
SUMMER = {"a": ["2026-06-15", "2026-09-01"], "b": ["2027-06-15", "2027-09-01"]}


def quiet(_line):
    pass


class TransferWindowTests(unittest.TestCase):
    def test_window_runs_from_the_first_opening_to_the_day_after_the_last_close(self):
        for day, is_open in (("2026-12-27", False), ("2026-12-28", True), ("2027-02-01", True),
                             ("2027-02-02", True), ("2027-02-03", False)):
            with self.subTest(day=day):
                self.assertEqual(tw.current_period(WINTER, day), ["2026-12-28", "2027-02-01"] if is_open else None)

    def test_separate_windows_are_not_joined(self):
        self.assertEqual(tw.periods({"ENG": [["2026-06-15", "2026-09-01"], ["2027-01-01", "2027-02-01"]],
                                     "ITA": [["2026-06-29", "2026-09-02"]]}),
                         [["2026-06-15", "2026-09-02"], ["2027-01-01", "2027-02-01"]])

    def test_next_window_is_read_on_the_last_day(self):
        fetch = mock.Mock(return_value=SUMMER)
        self.assertEqual(tw.update_windows(WINTER, "2027-01-31", fetch, quiet), WINTER)
        fetch.assert_not_called()
        windows = tw.update_windows(WINTER, "2027-02-01", fetch, quiet)
        self.assertEqual(windows["ENG"], [["2027-01-01", "2027-02-01"], ["2027-06-15", "2027-09-01"]])
        self.assertEqual(tw.current_period(windows, "2027-02-02"), ["2026-12-28", "2027-02-01"])

    def test_unpublished_or_unavailable_window_is_asked_again_and_keeps_the_dates(self):
        for fetch in (mock.Mock(return_value={"a": ["2027-01-01", "2027-02-01"]}), mock.Mock(side_effect=Unknown("down"))):
            for day in ("2027-02-01", "2027-02-02"):
                self.assertEqual(tw.update_windows(WINTER, day, fetch, quiet), WINTER)
            self.assertEqual(fetch.call_count, 10)

    def run_nations(self, results):
        with mock.patch.object(tw.nations, "select", return_value=list(results)), \
                mock.patch.object(tw.playerfile, "read", return_value=[{"card_type": "Highlight"}]), \
                mock.patch.object(tw.moved, "prune_country",
                                  side_effect=lambda country, **_: {"remove": [], "unclear": [], **results[country]}) as prune:
            return tw.affected_nations("2027-01-10", quiet), prune

    def test_lists_nations_with_a_card_to_remove_and_changes_nothing(self):
        row = {"name": "Ana", "pos": "CF", "rating": 90.0}
        found, prune = self.run_nations({"spain": {"remove": [(row, "moved")]}, "italy": {"unclear": [(row, "retired")]}})
        self.assertEqual(found, (["spain"], False))
        self.assertTrue(all(call.kwargs["dry_run"] for call in prune.call_args_list))

    def test_stops_when_a_source_is_down(self):
        down = {"unclear": [({}, "Transfermarkt did not answer (403)")]}
        found, prune = self.run_nations({name: down for name in "abcde"})
        self.assertEqual((found, prune.call_count), (([], True), 3))

    def test_moved_reserve_cards_are_taken_out(self):
        gone, kept, new = ({"name": name, "position": "CF", "rating": 90.0} for name in ("Gone", "Kept", "New"))
        checked = [(gone, "remove", "moved"), (kept, "wait", "loan")], [new]
        for dry_run in (True, False):
            with mock.patch.object(tw.reserve, "check_highlights", return_value=checked), \
                    mock.patch.object(tw.reserve, "take_out") as take_out:
                self.assertEqual(tw.prune_reserve("2027-01-10", dry_run, quiet), (1, False))
            self.assertEqual(take_out.call_args_list, [] if dry_run else [mock.call([gone])])


if __name__ == "__main__":
    unittest.main()
