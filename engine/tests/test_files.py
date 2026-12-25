import unittest
from unittest import mock

from common import nations, playerfile

HEADER = "name, position, rating, recent, card, proficient, semiproficient\n"


class PlayersFileTest(unittest.TestCase):
    def test_rows_are_saved_in_one_tidy_form(self):
        rows = playerfile.parse("name,position,rating,recent,card,proficient,semiproficient\n"
                                "Keeper,gk,72,no,standrd,GK\n"
                                "Nine , CF , 96.1 , TRUE , big time , CF  SS , lwf\n")
        text = HEADER + "Nine, CF, 96.10, true, BigTime, CF SS, LWF\nKeeper, GK, 72.00, false, Standard, GK,\n"
        self.assertEqual(playerfile.dump(rows), text)
        self.assertEqual(playerfile.dump(playerfile.parse(text)), text)

    def test_old_rows_and_rows_without_recent_can_be_pasted_in(self):
        rows = playerfile.parse(HEADER + "Nine, CF, 96.10, True, Highlight, [CF, SS], []\nTen, AMF, 90.00, Epic, AMF, SS\n")
        self.assertEqual([(r["name"], r["recent"], r["card_type"], r["proficient_positions"]) for r in rows],
                         [("Nine", True, "Highlight", "CF,SS"), ("Ten", False, "Epic", "AMF")])

    def test_reserve_rows_have_no_recent_column(self):
        rows = playerfile.parse(HEADER + "Nine, CF, 96.10, false, Highlight, CF, SS\n")
        self.assertEqual(playerfile.dump(rows, playerfile.RESERVE_COLUMNS),
                         "name, position, rating, card, proficient, semiproficient\nNine, CF, 96.10, Highlight, CF, SS\n")

    def test_every_bad_line_is_reported_with_its_number(self):
        text = HEADER + "Nine, CFF, 96, true, Epic, CF,\nTen, CF, 9o, true, Epic, CF,\nSix, CF, 90, true, Epic, CF, SS, LWF\n"
        rows, errors = playerfile.scan(text)
        self.assertEqual(rows, [])
        self.assertEqual([error.split(":")[0] for error in errors], ["line 2", "line 3", "line 4"])


class SelectionTest(unittest.TestCase):
    def setUp(self):
        groups = {"spain": "contender", "italy": "contender", "ghana": "backup", "samoa": "reserve"}
        for p in (mock.patch.object(nations, "groups", lambda: groups),
                  mock.patch.object(nations, "players_path", lambda country: nations.ROOT / "requirements.txt")):
            p.start()
            self.addCleanup(p.stop)

    def test_groups_and_nations_can_be_mixed(self):
        self.assertEqual(nations.select(["samoa", "contenders", "italy"]), ["samoa", "italy", "spain"])
        self.assertEqual(nations.select([]), ["italy", "spain", "ghana", "samoa"])

    def test_an_unknown_name_gets_a_suggestion(self):
        with self.assertRaisesRegex(ValueError, "Did you mean ghana"):
            nations.select(["gana"])


if __name__ == "__main__":
    unittest.main()
