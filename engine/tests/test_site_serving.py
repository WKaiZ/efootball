import unittest

import efootball_build as build


def snap(day, *spots):
    return {"d": day, "a": [["first", "starters", "SS", number, 90.0] for number in spots], "p": None}


class ServingDatesTest(unittest.TestCase):
    def dates(self, history, pos="SS", number=10):
        player = {"name": "Ruud Gullit", "pos": pos, "number": number, "since": "2026-12-20"}
        build.add_serving_dates([player], {"Ruud Gullit": history})
        return player["posSince"], player["numberSince"]

    def test_days_at_another_position_do_not_count(self):
        history = {"CF": [snap("2026-04-23", 10)], "SS": [snap("2026-12-20", 7)]}
        self.assertEqual(self.dates(history, "SS", 7), ("2026-12-20", "2026-12-20"))
        self.assertEqual(self.dates(history, "CF", 10), ("2026-04-23", "2026-04-23"))

    def test_a_number_can_move_with_the_player_to_another_position(self):
        history = {"CF": [snap("2026-04-23", 10), snap("2026-08-08")], "SS": [snap("2026-08-08", 10)]}
        self.assertEqual(self.dates(history), ("2026-08-08", "2026-04-23"))

    def test_a_break_starts_the_count_again(self):
        history = {"SS": [snap("2026-04-23", 10), snap("2026-06-01"), snap("2026-07-01", 10), snap("2026-08-01", 9)]}
        self.assertEqual(self.dates(history, number=9), ("2026-07-01", "2026-08-01"))
