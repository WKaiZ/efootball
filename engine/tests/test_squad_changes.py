import unittest

from common import squadfile
from scripts.print_squad_changes import format_changes, squad_changes, tactic_changes

VACANT = "VACANT"


def row(slot, name=None, pos=None, rating=70.0, number=1):
    if name is None:
        return {"slot": slot, "player": None, "position": None, "rating": None, "number": None}
    return {"slot": slot, "player": name, "position": pos or slot, "rating": float(rating), "number": number}


def squad(starters, substitutes=(), wildcards=(), title="First"):
    sections = (("starters", starters), ("substitutes", substitutes), ("wildcard", wildcards))
    return [{"squad": title.lower(), "section": section, **place} for section, rows in sections for place in rows]


def changes(before, after):
    return squad_changes(*(squadfile.dump(rows) if rows else "" for rows in (before, after)))


class SquadChangesTest(unittest.TestCase):
    def test_the_same_squad_has_no_changes(self):
        rows = squad([row("CF", "Nine"), row("GK", "Keeper")], [row("CF")], [row("WILD")])
        self.assertEqual(changes(rows, rows), [])

    def test_name_rating_and_number_changes_are_one_row_each(self):
        before = squad([row("CF", "Nine"), row("GK", "Keeper", rating=72)])
        for after_row, now in ((row("GK", "Other", rating=72), "Other (GK 72.00) #1"),
                               (row("GK", "Keeper", rating=73), "Keeper (GK 73.00) #1"),
                               (row("GK", "Keeper", rating=72, number=12), "Keeper (GK 72.00) #12")):
            with self.subTest(now=now):
                self.assertEqual(changes(before, squad([row("CF", "Nine"), after_row])),
                                 [("Starters", [("GK", "Keeper (GK 72.00) #1", now)])])

    def test_a_new_centre_back_does_not_repeat_the_one_who_stayed(self):
        before = squad([row("CB", "Stays", rating=70), row("CB", "Leaves", rating=68)])
        after = squad([row("CB", "Arrives", rating=75), row("CB", "Stays", rating=70)])
        self.assertEqual(changes(before, after),
                         [("Starters", [("CB", "Leaves (CB 68.00) #1", "Arrives (CB 75.00) #1")])])

    def test_changes_are_grouped_by_squad_and_section(self):
        before = squad([row("CF", "Nine")], [row("CF")], [row("WILD", "Extra", "GK")], "First") + \
            squad([row("CF")], [row("CF")], [row("WILD")], "Second")
        after = squad([row("CF", "Nine")], [row("CF", "Sub")], [row("WILD")], "First") + \
            squad([row("CF", "Extra", "GK")], [row("CF")], [row("WILD")], "Second")
        self.assertEqual(changes(before, after), [
            ("First Squad · Substitutes", [("CF", VACANT, "Sub (CF 70.00) #1")]),
            ("First Squad · Wildcard", [("WILD", "Extra (GK 70.00) #1", VACANT)]),
            ("Second Squad · Starters", [("CF", VACANT, "Extra (GK 70.00) #1")]),
        ])

    def test_new_squad_new_file_and_switched_slot(self):
        one, two = squad([row("LWF", "Wing")]), squad([row("LMF", "Wide")], title="Second")
        self.assertEqual(changes([], one), [("Starters", [("LWF", VACANT, "Wing (LWF 70.00) #1")])])
        self.assertEqual(changes(one, squad([row("LMF", "Wide")])),
                         [("Starters", [("LWF→LMF", "Wing (LWF 70.00) #1", "Wide (LMF 70.00) #1")])])
        self.assertEqual(changes(one, squad([row("LWF", "Wing")]) + two),
                         [("Second Squad · Starters", [("LMF", VACANT, "Wide (LMF 70.00) #1")])])

    def test_arrows_line_up(self):
        lines = format_changes([("Starters", [("CF", VACANT, "Şamämmet (CF 70.00) #1"), ("WILD", "Ağa (GK 70.00) #2", VACANT)])])
        self.assertEqual(len({line.index("→") for line in lines[1:]}), 1)

    def test_tactics_are_saved_read_back_and_compared(self):
        first = squad([row("CF", "Nine")])
        second = squad([row("CF", "Ten")], title="Second")
        links = [("LINK-UP", "Pass C: Ten → Nine"), ("LINK-UP", "Pass D: Six → Nine")]
        old = {"first": [("MANAGER", "Mikel Arteta"), ("PLAYSTYLE", "Overload 90"), ("CAPTAIN", "Nine"), *links],
               "second": [("MANAGER", "Hansi Flick"), ("PLAYSTYLE", "Quick Counter 90"), ("CAPTAIN", "none"),
                          ("LINK-UP", "none")]}
        new = {"first": [("MANAGER", "Hansi Flick"), ("PLAYSTYLE", "Overload 90"), ("CAPTAIN", "Ten"), links[0], ("LINK-UP", "Pass D: none → Nine")],
               "second": [*old["second"][:3], ("LINK-UP", "Pass C: Ten → Nine")]}
        before, after = squadfile.dump(first + second, old), squadfile.dump(first + second, new)
        self.assertEqual(squadfile.tactics(before), old)
        self.assertEqual(squadfile.parse(before), first + second)
        self.assertEqual(squad_changes(before, after), [])
        self.assertEqual(tactic_changes(before, before), [])
        self.assertEqual(tactic_changes(before, after), [
            ("First Squad · Tactics", [("MANAGER", "Mikel Arteta", "Hansi Flick"), ("CAPTAIN", "Nine", "Ten"),
                                       ("LINK-UP", "Pass D: Six → Nine", "Pass D: none → Nine")]),
            ("Second Squad · Tactics", [("LINK-UP", "none", "Pass C: Ten → Nine")]),
        ])


if __name__ == "__main__":
    unittest.main()
