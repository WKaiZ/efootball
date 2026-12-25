import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import card_release
import cardfetch
import clubs
import prune_moved_highlights as pm
import tmfetch

CLUBS = {
    "1": ("Arsenal FC", 189, "1"), "2": ("Getafe CF", 157, "2"), "3": ("Inter Miami CF", 184, "3"),
    "4": ("Retired", 0, "4"), "5": ("Real Madrid", 157, "5"), "6": ("Real Madrid Castilla", 157, "5"),
    "7": ("Without Club", 0, "7"), "8": ("Santos FC", 26, "8"),
}
NATIONS = {"spain", "argentina"}
WINDOWS = {"a": ["2026-06-15", "2026-09-01"], "b": ["2027-01-01", "2027-02-01"]}


def transfer(day, src, dst, kind="STANDARD", pending=False):
    return {"transferSource": {"clubId": src}, "transferDestination": {"clubId": dst},
            "details": {"date": f"{day}T00:00:00+02:00", "isPending": pending}, "typeDetails": {"type": kind}}


def history(*transfers):
    return {"history": {"terminated": list(reversed(transfers))}}


class FakeSources(pm.Sources):
    def __init__(self, transfers=(), today="2026-12-19", released=None):
        self.today = today
        self.history = history(*transfers)
        self.released = released
        self.entries = {}
        self.histories = {}

    def card(self, card_id):
        return self.entries.get(card_id, {})

    def save_card(self, card_id, **values):
        self.entries[card_id] = {**self.card(card_id), **values}

    def club(self, club_id):
        name, country, main = CLUBS.get(club_id, ("", 0, club_id))
        return {"name": name, "country": country, "main": main}

    def fetch_moves(self, pid):
        return card_release.moves_of(self.history, self.main, self.today)

    def released_by(self, row, day):
        if self.released is None:
            raise AssertionError("release date not needed")
        return self.released <= day

    def deadline(self, club_id, returned):
        return pm.deadline(WINDOWS, returned)


def judge(team, current, *transfers, **kwargs):
    row = {"card": "c1", "pid": "p1", "country": "spain", "name": "Player", "pos": "CF", "rating": 95.0, "asof": None}
    return pm.judge(row, team, current, FakeSources(transfers, **kwargs), NATIONS)


class JudgeTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(clubs, "_aliases", {"madrid chamartin b": "Real Madrid"})
        patch.start()
        self.addCleanup(patch.stop)

    def test_same_club_is_kept_without_a_transfer_lookup(self):
        self.assertEqual(judge("Arsenal FC", "1")[0], "keep")
        self.assertEqual(judge("Madrid Chamartin B", "5")[0], "keep")

    def test_transferred_player_is_removed(self):
        verdict, why = judge("Getafe CF", "1", transfer("2026-08-10", "2", "1"))
        self.assertEqual(verdict, "remove")
        self.assertIn("now at Arsenal FC since 2026-08-10", why)

    def test_player_loaned_out_by_the_club_on_the_card_is_removed(self):
        verdict, why = judge("Arsenal FC", "2", transfer("2022-07-01", "8", "1"),
                             transfer("2026-08-10", "1", "2", pm.LOAN))
        self.assertEqual(verdict, "remove")
        self.assertIn("on loan at Getafe CF", why)

    def test_player_back_at_the_club_on_the_card_is_kept(self):
        self.assertEqual(judge("Arsenal FC", "1", transfer("2025-08-10", "1", "2", pm.LOAN),
                               transfer("2026-06-30", "2", "1", pm.LOAN_RETURN))[0], "keep")

    def test_loan_card_is_kept_until_the_deadline_after_the_return(self):
        loan = (transfer("2025-08-10", "1", "2", pm.LOAN), transfer("2026-06-30", "2", "1", pm.LOAN_RETURN))
        self.assertEqual(judge("Getafe CF", "1", *loan, today="2026-07-15")[0], "wait")
        self.assertEqual(judge("Getafe CF", "1", *loan, today="2026-09-01")[0], "wait")
        self.assertEqual(judge("Getafe CF", "1", *loan, today="2026-09-02")[0], "remove")

    def test_winter_return_waits_for_the_winter_deadline(self):
        loan = (transfer("2026-08-10", "1", "2", pm.LOAN), transfer("2026-12-31", "2", "1", pm.LOAN_RETURN))
        self.assertEqual(judge("Getafe CF", "1", *loan, today="2027-02-01")[0], "wait")
        self.assertEqual(judge("Getafe CF", "1", *loan, today="2027-02-02")[0], "remove")

    def test_returned_player_loaned_elsewhere_is_removed(self):
        self.assertEqual(judge("Getafe CF", "8", transfer("2025-08-10", "1", "2", pm.LOAN),
                               transfer("2026-06-30", "2", "1", pm.LOAN_RETURN),
                               transfer("2026-07-10", "1", "8", pm.LOAN), today="2026-07-15")[0], "remove")

    def test_nation_card_uses_the_club_at_its_release(self):
        move = transfer("2026-08-10", "2", "1")
        self.assertEqual(judge("Spain", "1", move, released="2026-09-03")[0], "keep")
        self.assertEqual(judge("Spain", "1", move, released="2026-08-10")[0], "keep")
        verdict, why = judge("Spain", "1", move, released="2026-08-09")
        self.assertEqual(verdict, "remove")
        self.assertIn("Spain card released while at Getafe CF", why)

    def test_nation_card_from_a_loan_waits_for_the_deadline(self):
        loan = (transfer("2025-08-10", "1", "2", pm.LOAN), transfer("2026-06-30", "2", "1", pm.LOAN_RETURN))
        self.assertEqual(judge("Spain", "1", *loan, released="2026-03-20", today="2026-08-01")[0], "wait")
        self.assertEqual(judge("Spain", "1", *loan, released="2026-03-20", today="2026-10-01")[0], "remove")

    def test_loan_made_permanent_is_one_stay(self):
        stay = (transfer("2025-07-25", "5", "3", pm.LOAN), transfer("2025-12-31", "3", "5", pm.LOAN_RETURN),
                transfer("2026-01-26", "5", "3"))
        self.assertEqual(judge("Argentina", "3", *stay, released="2026-01-08")[0], "keep")
        verdict, why = judge("Real Madrid", "3", *stay)
        self.assertEqual(verdict, "remove")
        self.assertIn("now at Inter Miami CF since 2025-07-25", why)

    def test_transfers_on_the_same_day_follow_each_other(self):
        listed = (transfer("2016-07-01", "5", "1"), transfer("2018-07-01", "2", "1", pm.LOAN), transfer("2018-07-01", "1", "2"),
                  transfer("2019-06-30", "1", "2", pm.LOAN_RETURN), transfer("2019-07-01", "2", "1"))
        main = FakeSources().main
        self.assertEqual([(move["from"], move["to"]) for move in card_release.moves_of(history(*listed), main, "2026-12-19")],
                         [("5", "1"), ("1", "2"), ("2", "1")])
        self.assertEqual(judge("Spain", "1", *listed, released="2026-03-01")[0], "keep")

    def test_unknown_made_up_club_uses_the_release_date(self):
        move = transfer("2026-08-10", "2", "1")
        self.assertEqual(judge("Nowhere RB", "1", move, released="2026-09-03")[0], "keep")
        self.assertEqual(judge("Nowhere RB", "1", move, released="2026-03-03")[0], "remove")

    def test_reserve_team_counts_as_its_first_team(self):
        self.assertEqual(judge("Real Madrid", "6", transfer("2026-07-01", "5", "6", "INTERNAL_TRANSFER"))[0], "keep")
        self.assertEqual(judge("Spain", "6", transfer("2026-07-01", "5", "6", "INTERNAL_TRANSFER"),
                               released="2026-01-01")[0], "keep")

    def test_player_without_a_club_is_not_removed(self):
        self.assertEqual(judge("Getafe CF", "4", transfer("2026-07-01", "2", "4"))[0], "unclear")
        self.assertEqual(judge("Getafe CF", "")[0], "unclear")

    def test_card_released_between_clubs_is_kept(self):
        self.assertEqual(judge("Spain", "1", transfer("2026-07-01", "2", "7"), transfer("2026-09-02", "7", "1"),
                               released="2026-08-01")[0], "keep")

    def test_future_and_pending_transfers_do_not_count(self):
        self.assertEqual(judge("Spain", "2", transfer("2022-07-01", "8", "2"), transfer("2027-01-01", "2", "1"),
                               transfer("2026-12-01", "2", "1", pending=True), released="2026-03-01")[0], "keep")

    def test_release_club_is_looked_up_once(self):
        row = {"card": "c1", "pid": "p1", "country": "spain", "name": "Player", "pos": "CF", "rating": 95.0, "asof": None}
        sources = FakeSources([transfer("2026-08-10", "2", "1")], released="2026-09-03")
        self.assertEqual(pm.judge(row, "Spain", "1", sources, NATIONS)[0], "keep")
        sources.released = None
        self.assertEqual(pm.judge(row, "Spain", "1", sources, NATIONS)[0], "keep")


class DeadlineTest(unittest.TestCase):
    def test_first_window_that_closes_after_the_return(self):
        self.assertEqual(pm.deadline(WINDOWS, "2026-06-30"), "2026-09-01")
        self.assertEqual(pm.deadline(WINDOWS, "2026-11-01"), "2027-02-01")

    def test_a_year_at_most_when_no_window_is_published(self):
        self.assertEqual(pm.deadline(WINDOWS, "2027-03-01"), "2028-02-29")
        self.assertEqual(pm.deadline({}, "2026-12-31"), "2027-12-31")

    def test_windows_are_read_from_the_association_page(self):
        def item(key, start, end):
            return {"id": key, "startDate": f"{start}T00:00:00", "endDate": f"{end}T00:00:00"}

        def calendar(*items):
            return {"timelineData": [{"data": [{"timelineItems": list(items)}]}]}

        page = '<script>{"x":1,"transferRegistrationCalendar":' + json.dumps({
            "men": calendar(item("9season", "2026-07-01", "2027-06-30"),
                            item("9firstRegistration", "2026-06-15", "2026-09-01")),
            "women": calendar(item("8firstRegistration", "2026-06-20", "2026-09-04")),
        }) + ',"y":2}</script>'
        self.assertEqual(pm.parse_windows(page), {"9firstRegistration": ["2026-06-15", "2026-09-01"]})
        self.assertEqual(pm.parse_windows('"transferRegistrationCalendar":null'), {})
        self.assertEqual(pm.parse_windows("<html></html>"), {})


class ReleaseDateTest(unittest.TestCase):
    def setUp(self):
        self.sources = pm.Sources("2026-12-19")
        self.sources.site_cards = {}
        for target, value in (("_pace", lambda seconds: None), ("nation_id", lambda country: ("9", False))):
            patch = mock.patch.object(cardfetch, target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def row(self, card, **values):
        return {"card": card, "country": "spain", "query": "Some Player", "pos": "CF", "ovr": 84, "asof": None, **values}

    def test_one_search_settles_every_card_of_a_player(self):
        with mock.patch.object(cardfetch, "search", return_value=([{"id": "r1"}, {"id": "r2"}], False)) as search:
            self.assertFalse(self.sources.released_by(self.row("r1"), "2026-08-09"))
            self.assertFalse(self.sources.released_by(self.row("r2"), "2026-08-09"))
        self.assertEqual(search.call_count, 1)
        self.assertEqual(search.call_args.kwargs["since"], "2026-08-10")

    def test_card_released_before_the_move(self):
        def search(name, pos, page, since=None, as_of=None, **_):
            return ([{"id": "r3"}] if as_of == "2026-08-09" else []), False

        with mock.patch.object(cardfetch, "search", side_effect=search):
            self.assertTrue(self.sources.released_by(self.row("r3"), "2026-08-09"))

    def test_known_date_needs_no_search(self):
        with mock.patch.object(cardfetch, "search", side_effect=AssertionError):
            self.assertTrue(self.sources.released_by(self.row("r4", asof="2026-03-20"), "2026-08-09"))

    def test_card_pesdb_does_not_list_stays_unknown(self):
        with mock.patch.object(cardfetch, "search", return_value=([], False)):
            with self.assertRaises(pm.Unknown):
                self.sources.released_by(self.row("r5"), "2026-08-09")
        self.assertEqual(self.sources.card("r5")["undated"], "2026-12-19")


class PruneTest(unittest.TestCase):
    TEXT = ("name, position, rating, recent, card, proficient, semiproficient\n"
            "Mover, CF, 95.00, false, Highlight, CF,\n"
            "Stayer, CF, 94.00, true, Highlight, CF,\n"
            "Mover, SS, 99.00, false, Epic, SS,\n"
            "Mover, AMF, 75.00, false, Standard, AMF,\n")

    def run_prune(self, results, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            path, report = Path(folder) / "x.csv", Path(folder) / "report"
            path.write_text(self.TEXT, encoding="utf-8")
            rows = [{"line": 2, "name": "Mover", "pos": "CF", "rating": 95.0},
                    {"line": 3, "name": "Stayer", "pos": "CF", "rating": 94.0}]
            out = []
            with mock.patch.object(pm, "players_path", return_value=path), \
                    mock.patch.dict(os.environ, {"EFOOTBALL_WORKFLOW_REPORT": str(report)}), \
                    mock.patch.object(pm, "highlight_rows", return_value=rows), \
                    mock.patch.object(pm, "check", return_value=[(r, *v) for r, v in zip(rows, results)]):
                pm.prune_country("x", out=out.append, **kwargs)
            shown = report.read_text(encoding="utf-8") if report.exists() else ""
            return path.read_text(encoding="utf-8"), shown, "\n".join(out)

    def test_only_the_highlight_row_is_removed(self):
        text, shown, _out = self.run_prune([("remove", "moved"), ("keep", "")])
        self.assertEqual(text, self.TEXT.replace("Mover, CF, 95.00, false, Highlight, CF,\n", ""))
        self.assertIn("Mover (CF 95.00): moved", shown)

    def test_dry_run_and_undecided_rows_change_nothing(self):
        text, shown, out = self.run_prune([("remove", "moved"), ("keep", "")], dry_run=True)
        self.assertEqual((text, shown), (self.TEXT, ""))
        self.assertIn("1 would be removed", out)
        text, _shown, out = self.run_prune([("wait", "back"), ("unclear", "no answer")])
        self.assertEqual(text, self.TEXT)
        self.assertIn("? Stayer (CF 94.00): no answer", out)

    def test_cards_are_kept_when_transfermarkt_does_not_answer(self):
        rows = [{"card": "c1", "pid": "1"}, {"card": None, "pid": "2"}, {"card": "c3", "pid": None}]
        with mock.patch.object(tmfetch, "api_by_id", side_effect=tmfetch.Blocked("down")):
            results = pm.check(rows, pm.Sources("2026-12-19"), NATIONS)
        self.assertEqual([verdict for _row, verdict, _why in results], ["unclear"] * 3)

    def test_one_failed_transfermarkt_request_is_tried_again(self):
        answers = [tmfetch.Blocked("timeout"), {"1": {"clubAssignments": []}}]
        with mock.patch.object(tmfetch, "api_by_id", side_effect=answers):
            self.assertEqual(list(pm.Sources("2026-12-19").current_players(["1"])), ["1"])


class WrongPlayerTest(unittest.TestCase):
    def test_goalkeeper_row_linked_to_a_defender_is_reported(self):
        defender = {"attributes": {"positionGroup": "DEFENDER", "position": {"name": "Right-Back"}}}
        keeper = {"attributes": {"positionGroup": "GOALKEEPER", "position": {"name": "Goalkeeper"}}}
        self.assertIn("61891, a Right-Back", pm.other_player({"pid": "61891", "pos": "GK"}, defender))
        self.assertIsNotNone(pm.other_player({"pid": "1", "pos": "CF"}, keeper))
        self.assertIsNone(pm.other_player({"pid": "1", "pos": "GK"}, keeper))
        self.assertIsNone(pm.other_player({"pid": "1", "pos": "CF"}, defender))
        self.assertIsNone(pm.other_player({"pid": "1", "pos": "CF"}, {}))


if __name__ == "__main__":
    unittest.main()
