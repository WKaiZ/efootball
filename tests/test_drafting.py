import unittest

from tests.support import Roster, filler, names_at, vacant_slots


def with_centre_backs(roster, count=4):
    for k in range(count):
        roster.card(f"cb{k}", "CB", 72.0 - k, numbers=[40 + k], name=f"Centre Back {k}")
    return roster


def first_squad(roster, group="backup"):
    return roster.draft(group)[0]


class StarterStageTest(unittest.TestCase):
    def test_non_standard_proficient_beats_standard_main(self):
        roster = filler(Roster(), skip=("CF",))
        roster.card("std_cf", "CF", 85.0, numbers=[9], name="Standard Striker")
        roster.card("hl_ss", "SS", 80.0, "Highlight", prof=("CF",), numbers=[10], name="Highlight Forward")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.starters, "CF"), ["Highlight Forward"])
        self.assertEqual(names_at(squad.substitutes, "CF"), ["Standard Striker"])

    def test_semi_proficient_never_starts(self):
        roster = filler(Roster())
        roster.card("semi_cb", "DMF", 66.0, semi=("CB",), numbers=[4], name="Semi Back")
        squad = first_squad(roster)
        self.assertEqual(vacant_slots(squad.formation, squad.starters), ["CB", "CB"])
        self.assertEqual(names_at(squad.substitutes, "CB"), ["Semi Back"])
        self.assertNotIn("Semi Back", [a.player.name for a in squad.starters if a])

    def test_highest_rating_across_open_slots_wins(self):
        roster = filler(Roster(), skip=("CMF", "DMF"))
        roster.card("mid", "CMF", 74.0, prof=("DMF",), numbers=[8], name="Midfielder")
        roster.card("anchor", "DMF", 72.0, numbers=[6], name="Anchor")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.starters, "CMF"), ["Midfielder"])
        self.assertEqual(names_at(squad.starters, "DMF"), ["Anchor"])


class SubstituteTest(unittest.TestCase):
    def test_wing_sub_prefers_direct_wingers_then_ss(self):
        roster = filler(Roster(), skip=("LWF",))
        roster.card("lwf_star", "LWF", 95.0, "Epic", numbers=[11], name="Wing Star")
        roster.card("lwf_std", "LWF", 72.0, numbers=[17], name="Wing Standard")
        roster.card("ss_epic", "SS", 97.0, "Epic", numbers=[14], name="Shadow Epic")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.starters, "LWF"), ["Wing Star"])
        self.assertEqual(names_at(squad.substitutes, "LWF"), ["Wing Standard"])

    def test_wing_sub_takes_non_standard_ss_before_standard_ss(self):
        roster = filler(Roster(), skip=("LWF",))
        roster.card("lwf_star", "LWF", 95.0, "Epic", numbers=[11], name="Wing Star")
        roster.card("ss_std", "SS", 84.0, numbers=[18], name="Shadow Standard")
        roster.card("ss_hl", "SS", 90.0, "Highlight", numbers=[14], name="Shadow Highlight")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.substitutes, "LWF"), ["Shadow Highlight"])

    def test_ss_fills_wing_sub_slot_when_the_wing_starter_slot_is_vacant(self):
        roster = with_centre_backs(filler(Roster(), skip=("LWF",)))
        roster.card("ss_hl", "SS", 93.0, "Highlight", numbers=[14], name="Shadow Star")
        squad = first_squad(roster)
        self.assertEqual(vacant_slots(squad.formation, squad.starters), ["LWF"])
        self.assertEqual(names_at(squad.substitutes, "LWF"), ["Shadow Star"])
        self.assertEqual([a.player.name for a in squad.wildcards], [])

    def test_ss_with_wing_proficiency_starts_rather_than_benching(self):
        roster = with_centre_backs(filler(Roster(), skip=("LWF",)))
        roster.card("ss_hl", "SS", 93.0, "Highlight", prof=("LWF",), numbers=[14], name="Shadow Star")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.starters, "LWF"), ["Shadow Star"])
        self.assertEqual(names_at(squad.substitutes, "LWF"), [])

    def test_player_appears_once_even_with_several_cards(self):
        roster = filler(Roster(), skip=("CF", "LWF"))
        roster.card("dual", "CF", 96.0, "Epic", numbers=[9], name="Dual Card")
        roster.card("dual", "LWF", 94.0, "Epic", name="Dual Card")
        squad = first_squad(roster)
        everyone = [a.player.player_id for a in squad.starters + squad.substitutes + squad.wildcards if a]
        self.assertEqual(everyone.count("dual"), 1)
        self.assertEqual(len(everyone), len(set(everyone)))


class JerseyTest(unittest.TestCase):
    def test_recent_player_keeps_most_recent_number(self):
        roster = filler(Roster(), skip=("CF", "AMF"))
        roster.card("old_star", "CF", 99.0, "Epic", numbers=[10, 9], name="Old Star")
        roster.card("recent_ten", "AMF", 95.0, "Highlight", recent=True, numbers=[10, 21], name="Recent Ten")
        squad = first_squad(roster)
        number = {a.player.name: a.jersey for a in squad.starters if a}
        self.assertEqual(number["Recent Ten"], 10)
        self.assertEqual(number["Old Star"], 9)

    def test_epic_uses_most_worn_number_others_newest(self):
        roster = filler(Roster(), skip=("CF", "AMF"))
        roster.card("epic", "CF", 99.0, "Epic", numbers=[19, 9, 9, 9], name="Epic Nine")
        roster.card("hl", "AMF", 95.0, "Highlight", numbers=[20, 8, 8, 8], name="Highlight Twenty")
        squad = first_squad(roster)
        number = {a.player.name: a.jersey for a in squad.starters if a}
        self.assertEqual(number["Epic Nine"], 9)
        self.assertEqual(number["Highlight Twenty"], 20)

    def test_numbers_are_unique_and_worn(self):
        roster = filler(Roster())
        roster.card("cb_a", "CB", 80.0, numbers=[4, 5])
        roster.card("cb_b", "CB", 79.0, numbers=[4, 5])
        roster.card("cb_c", "CB", 78.0, numbers=[5, 4])
        squad = first_squad(roster)
        everyone = [a for a in squad.starters + squad.substitutes + squad.wildcards if a]
        numbers = [a.jersey for a in everyone]
        self.assertEqual(len(numbers), len(set(numbers)))
        history = {pid: [n for (n,) in roster.conn.execute(
            "SELECT number FROM jersey WHERE player_id = ?", (pid,))] for pid in {a.player.player_id for a in everyone}}
        for a in everyone:
            self.assertIn(a.jersey, history[a.player.player_id])


class VacancyTest(unittest.TestCase):
    def test_jersey_failure_opens_starter_vacancy_and_extra_wildcard(self):
        roster = filler(Roster())
        roster.card("cb_top", "CB", 95.0, "Epic", numbers=[4], name="Top Back")
        roster.card("cb_clash", "CB", 82.0, numbers=[4], name="Clashing Back")
        roster.card("wild", "CMF", 68.0, numbers=[30], name="Spare Mid")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.starters, "CB"), ["Top Back"])
        self.assertEqual(vacant_slots(squad.formation, squad.starters), ["CB"])
        everyone = [a.player.name for a in squad.starters + squad.substitutes + squad.wildcards if a]
        self.assertNotIn("Clashing Back", everyone)
        vacancies = sum(1 for a in squad.starters + squad.substitutes if a is None)
        self.assertLessEqual(len(squad.wildcards), 1 + vacancies)
        self.assertIn("Spare Mid", [a.player.name for a in squad.wildcards])

    def test_open_starter_cb_gets_candidate_before_substitute_cb(self):
        roster = filler(Roster())
        roster.card("cb_top", "CB", 95.0, "Epic", numbers=[4], name="Top Back")
        roster.card("cb_clash", "CB", 85.0, numbers=[4], name="Clashing Back")
        roster.card("cb_spare", "CB", 76.0, numbers=[15], name="Spare Back")
        roster.card("semi_cb", "DMF", 66.0, semi=("CB",), numbers=[26], name="Cover Back")
        squad = first_squad(roster)
        self.assertEqual(sorted(names_at(squad.starters, "CB")), ["Spare Back", "Top Back"])
        self.assertNotIn("Spare Back", [a.player.name for a in squad.substitutes if a])
        self.assertEqual(names_at(squad.substitutes, "CB"), ["Cover Back"])
        self.assertEqual(vacant_slots(squad.formation, squad.starters), [])

    def test_unused_player_fills_the_open_starter_cb_not_the_open_substitute_cb(self):
        roster = filler(Roster())
        roster.card("cb_top", "CB", 95.0, "Epic", numbers=[4], name="Top Back")
        roster.card("cb_clash", "CB", 85.0, numbers=[4], name="Clashing Back")
        roster.card("swing", "DMF", 68.0, prof=("CB",), numbers=[15], name="Swing Man")
        squad = first_squad(roster)
        self.assertEqual(sorted(names_at(squad.starters, "CB")), ["Swing Man", "Top Back"])
        self.assertEqual(names_at(squad.substitutes, "CB"), [])
        self.assertEqual(vacant_slots(squad.formation, squad.substitutes),
                         ["CB", "CB"])
        self.assertNotIn("Clashing Back", [a.player.name for a in squad.wildcards])

    def test_proficient_candidate_starts_instead_of_benching(self):
        roster = filler(Roster(), skip=("DMF",))
        roster.card("dmf_star", "DMF", 96.0, "Epic", numbers=[6], name="Holding Star")
        roster.card("cb_only", "CB", 80.0, numbers=[4], name="Only Back")
        roster.card("dmf_cb", "DMF", 74.0, prof=("CB",), numbers=[16], name="Utility")
        squad = first_squad(roster)
        self.assertEqual(sorted(names_at(squad.starters, "CB")), ["Only Back", "Utility"])
        self.assertNotIn("Utility", [a.player.name for a in squad.substitutes if a])


class TieBreakTest(unittest.TestCase):
    def test_equally_rated_candidates_go_to_the_earlier_formation_slot(self):
        roster = Roster()
        numbers = {"CF": 9, "RWF": 7, "AMF": 10, "CMF": 8, "DMF": 6, "LB": 3, "CB": 4, "RB": 2, "GK": 1}
        for slot, number in numbers.items():
            roster.card(f"epic_{slot.lower()}", slot, 90.0, "Epic", numbers=[number], name=f"Epic {slot}")
        roster.card("dual", "LWF", 80.0, numbers=[11], name="Dual Role")
        roster.card("dual", "CB", 80.0, name="Dual Role")
        roster.card("spare_cb", "CB", 70.0, numbers=[15], name="Spare Back")
        roster.card("spare_lwf", "LWF", 70.0, numbers=[17], name="Spare Wing")
        squad = first_squad(roster)
        self.assertEqual(names_at(squad.starters, "LWF"), ["Dual Role"])
        self.assertEqual(names_at(squad.starters, "CB"), ["Epic CB", "Spare Back"])
        self.assertEqual(names_at(squad.substitutes, "LWF"), ["Spare Wing"])


class MultiSquadTest(unittest.TestCase):
    def test_second_squad_excludes_used_cards_but_not_other_cards_of_the_player(self):
        roster = filler(Roster(), skip=("CF", "AMF"))
        roster.card("star", "CF", 99.0, "Epic", numbers=[9], name="Star")
        roster.card("star", "AMF", 97.0, "Epic", name="Star")
        roster.card("cf2", "CF", 80.0, numbers=[19], name="Backup Nine")
        first, second = roster.draft("challengers")
        self.assertEqual(names_at(first.starters, "CF"), ["Star"])
        self.assertEqual(names_at(second.starters, "AMF"), ["Star"])
        self.assertNotIn("Star", names_at(second.starters, "CF") + names_at(second.substitutes, "CF"))

    def test_squad_counts_per_group(self):
        roster = filler(Roster())
        self.assertEqual(len(roster.draft("contenders")), 3)
        self.assertEqual(len(roster.draft("challengers")), 2)
        self.assertEqual(len(roster.draft("backup")), 1)
        self.assertEqual(len(roster.draft("reserve")), 1)


class FormationTest(unittest.TestCase):
    def test_wing_switches_only_for_higher_special_tier(self):
        roster = filler(Roster(), skip=("LWF",))
        roster.card("lwf_hl", "LWF", 92.0, "Highlight", numbers=[11], name="Highlight Wing")
        roster.card("lmf_epic", "LMF", 96.0, "Epic", numbers=[7], name="Epic Wide")
        squad = first_squad(roster)
        self.assertEqual(squad.formation[1], "LMF")
        self.assertEqual(names_at(squad.starters, "LMF"), ["Epic Wide"])

    def test_equal_tier_keeps_default_slot(self):
        roster = filler(Roster(), skip=("LWF",))
        roster.card("lwf_epic", "LWF", 92.0, "Epic", numbers=[11], name="Epic Wing")
        roster.card("lmf_bt", "LMF", 96.0, "BigTime", numbers=[7], name="BigTime Wide")
        squad = first_squad(roster)
        self.assertEqual(squad.formation[1], "LWF")


if __name__ == "__main__":
    unittest.main()
