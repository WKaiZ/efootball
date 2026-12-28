import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import squad_tactics
from common import squadfile


def player(name, slot, card_id, rating=80):
    return {"name": name, "pos": slot, "slot": slot, "card": f"/player_cards/{card_id}_l.png",
            "card_type": "Standard", "rating": rating}


class SquadTacticsTests(unittest.TestCase):
    def test_same_foot_keeps_weaker_foot_player_on_natural_side(self):
        strong = player("Strong", "CB", 1)
        weak = player("Weak", "CB", 2)
        details = {"1": {"foot": "Right", "usage": "Regularly", "wf": 3},
                   "2": {"foot": "Right", "usage": "Rarely", "wf": 1}}
        self.assertEqual(squad_tactics.attack_sides([weak, strong], details), {"Strong": "left", "Weak": "right"})
        details["2"]["foot"] = "Left"
        self.assertEqual(squad_tactics.attack_sides([strong, weak], details), {"Weak": "left", "Strong": "right"})

    def test_captain_uses_highest_known_senior_caps(self):
        former = player("Former captain", "CMF", 3, 100)
        senior = player("Senior", "CB", 4)
        caps = {"Former captain": (2, False, None), "Senior": (100, False, None)}
        self.assertEqual(squad_tactics.captain([former, senior], caps), ("Senior", "100 senior caps on Transfermarkt"))
        self.assertIsNone(squad_tactics.captain([former], {"Former captain": (0, False, None)})[0])
        self.assertEqual(squad_tactics.captain([former, senior], {**caps, "Former captain": (2, True, None)}),
                         ("Former captain", "National team captain, 2 senior caps on Transfermarkt"))


class CaptainTieTests(unittest.TestCase):
    def test_older_player_is_captain_when_caps_are_equal(self):
        starters = [player("Young", "CF", 1, 99), player("Old", "CB", 2, 70), player("Unknown age", "GK", 3, 100)]
        records = {"Young": (50, False, "2000-01-01"), "Old": (50, False, "1990-01-01"), "Unknown age": (50, False, None)}
        self.assertEqual(squad_tactics.captain(starters, records)[0], "Old")
        self.assertEqual(squad_tactics.captain(starters, {**records, "Young": (51, False, "2000-01-01")})[0], "Young")


class DefensiveFormationTests(unittest.TestCase):
    def roles(self, central=("Nico Paz", "Enzo Fernández", "Alan Varela"),
              wide=("Emiliano Buendía", "Lionel Messi"), right_slot="RWF"):
        import defensive_formation as defense

        attacking = dict(zip(central, ("AMF", "CMF", "DMF")))
        attacking.update(zip(wide, ("LWF", right_slot)))
        attacking.update({role: role for role in ("GK", "RB", "LB", "CF")})
        attacking.update({"Left back": "CB", "Right back": "CB"})
        starters = [player(name, slot, index) for index, (name, slot) in enumerate(attacking.items(), 1)]
        sides = {"Left back": "left", "Right back": "right", central[1]: "left", central[2]: "right"}
        details = {
            str(index): {"prof": ["CMF", "DMF", "AMF", "LWF", "RWF", "LMF", "RMF"]}
            for index in range(1, 12)
        }
        return defense.lineup(starters, sides, details, {}, str.lower)

    def test_argentina_midfield_slots_in_4321(self):
        import defensive_formation as defense

        mapped = {name: (slot, x) for name, _, slot, x, _, _ in defense.map_preset(self.roles(), "4-3-2-1")}
        self.assertEqual(mapped["Alan Varela"], ("DMF", 50))
        self.assertEqual(mapped["Enzo Fernández"], ("CMF", 26.9))
        self.assertEqual(mapped["Nico Paz"], ("CMF", 73.1))

    def test_belgium_midfield_slots_in_433(self):
        import defensive_formation as defense

        roles = self.roles(("Kevin De Bruyne", "Roméo Lavia", "Amadou Onana"))
        mapped = {name: (slot, x) for name, _, slot, x, _, _ in defense.map_preset(roles, "4-3-3")}
        self.assertEqual(mapped["Amadou Onana"], ("DMF", 50))
        self.assertEqual(mapped["Roméo Lavia"], ("CMF", 26.9))
        self.assertEqual(mapped["Kevin De Bruyne"], ("CMF", 73.1))

    def test_4213_maps_wide_midfielder_to_default_winger_slot(self):
        import defensive_formation as defense

        roles = self.roles(("Kaká", "Danilo Santos", "Bruno Guimarães"), ("Ronaldinho", "Rodrygo"), "RMF")
        mapped = {name: (attack, slot) for name, attack, slot, *_ in defense.map_preset(roles, "4-2-1-3")}
        self.assertEqual(mapped["Rodrygo"], ("RWF", "RWF"))

    def test_rejects_preset_instead_of_swapping_players(self):
        import defensive_formation as defense

        roles = self.roles()
        name, attack, _, style = roles["MR"]
        roles["MR"] = name, attack, {"AMF", "DMF"}, style
        self.assertIsNone(defense.map_preset(roles, "4-3-2-1"))

    def test_croatia_slots_in_343(self):
        import defensive_formation as defense

        roles = self.roles(("Nikola Vlašić", "Luka Modrić", "Petar Sučić"), ("Martin Baturina", "Marco Pasalic"))
        for role, slot in (("PL", "CB"), ("RB", "RMF"), ("LB", "LMF")):
            name, attack, positions, style = roles[role]
            roles[role] = name, attack, positions | {slot}, style
        mapped = {name: (slot, x) for name, _, slot, x, _, _ in defense.map_preset(roles, "3-4-3")}
        self.assertEqual(mapped, {
            "GK": ("GK", 50), "Luka Modrić": ("CB", 50),
            "Right back": ("CB", 75), "Left back": ("CB", 25),
            "Petar Sučić": ("CMF", 61.5), "Nikola Vlašić": ("CMF", 38.5),
            "RB": ("RMF", 84.6), "LB": ("LMF", 15.4),
            "Marco Pasalic": ("RWF", 80.8), "Martin Baturina": ("LWF", 19.2), "CF": ("CF", 50),
        })

    def test_4231_to_4321_maps_wide_midfielders_to_cmfs(self):
        import defensive_formation as defense

        roles = self.roles(("Jude Bellingham", "Declan Rice", "Elliot Anderson"),
                           ("Paul Scholes", "Cole Palmer"), "RMF")
        name, _, positions, style = roles["LW"]
        roles["LW"] = name, "LMF", positions, style
        players = defense.map_preset(roles, "4-3-2-1", "4-2-3-1")
        central = {name: (slot, x) for name, _, slot, x, _, _ in players if slot in {"CMF", "DMF", "AMF"}}
        self.assertEqual(central, {
            "Declan Rice": ("AMF", 35.6), "Jude Bellingham": ("AMF", 64.4),
            "Paul Scholes": ("CMF", 26.9), "Cole Palmer": ("CMF", 73.1),
            "Elliot Anderson": ("DMF", 50),
        })

    def test_4213_to_442_maps_central_attacking_midfielder_to_right_cf(self):
        import defensive_formation as defense

        roles = self.roles(("Francesco Totti", "Roberto Donadoni", "Andrea Pirlo"))
        roles["A"] = "Francesco Totti", "AMF", {"CF", "AMF"}, ""
        roles["F"] = "Alessandro Del Piero", "CF", {"CF"}, ""
        players = defense.map_preset(roles, "4-4-2", "4-2-1-3")
        forwards = {name: x for name, _, slot, x, _, _ in players if slot == "CF"}
        self.assertEqual(forwards, {"Francesco Totti": 61.5, "Alessandro Del Piero": 38.5})

    def test_4231_to_442_maps_central_attacking_midfielder_to_right_forward(self):
        import defensive_formation as defense

        roles = self.roles(("Jude Bellingham", "Declan Rice", "Elliot Anderson"))
        roles["A"] = "Jude Bellingham", "AMF", {"CF", "SS"}, ""
        roles["F"] = "Michael Owen", "CF", {"CF"}, ""
        players = defense.map_preset(roles, "4-4-2", "4-2-3-1")
        forwards = {name: (slot, x) for name, _, slot, x, _, _ in players if slot in {"CF", "SS"}}
        self.assertEqual(forwards, {"Michael Owen": ("CF", 38.5), "Jude Bellingham": ("CF", 61.5)})

    def test_defensive_cf_slot_rejects_ss_only_player(self):
        import defensive_formation as defense

        roles = self.roles(("Jude Bellingham", "Declan Rice", "Elliot Anderson"))
        roles["A"] = "Jude Bellingham", "AMF", {"AMF", "SS"}, ""
        self.assertIsNone(defense.map_preset(roles, "4-4-2", "4-2-3-1"))

    def test_4213_to_3232_preserves_netherlands_slot_mapping(self):
        import defensive_formation as defense

        roles = self.roles(("Johan Cruyff", "Edgar Davids", "Clarence Seedorf"), ("Cody Gakpo", "Dirk Kuyt"))
        for role, name, pos in (
            ("F", "Ruud Gullit", "CF"), ("RW", "Dirk Kuyt", "CF"), ("LB", "Giovanni van Bronckhorst", "CB"),
            ("LCB", "Micky van de Ven", "CB"), ("RCB", "Jaap Stam", "CB"), ("RB", "Jurriën Timber", "RMF"),
        ):
            _, attack, positions, style = roles[role]
            roles[role] = name, attack, positions | {pos}, style
        players = defense.map_preset(roles, "3-2-3-2")
        self.assertEqual({name: (slot, x) for name, _, slot, x, _, _ in players}, {
            "GK": ("GK", 50), "Giovanni van Bronckhorst": ("CB", 25), "Micky van de Ven": ("CB", 50),
            "Jaap Stam": ("CB", 75), "Edgar Davids": ("DMF", 38.5), "Clarence Seedorf": ("DMF", 61.5),
            "Cody Gakpo": ("LMF", 13.5), "Jurriën Timber": ("RMF", 86.5), "Johan Cruyff": ("AMF", 50),
            "Ruud Gullit": ("CF", 38.5), "Dirk Kuyt": ("CF", 61.5),
        })

    def test_4213_to_3142_preserves_senegal_slot_mapping(self):
        import defensive_formation as defense

        roles = self.roles(("Ousseynou Fall Seck", "Lamine Camara", "Pape Gueye"),
                           ("Sadio Mané", "Ismaïla Sarr"))
        def mapped_player(role, name, slot):
            _, attack, positions, style = roles[role]
            return name, attack, positions | {slot}, style

        roles["Q"] = "Pape Gueye", "DMF", {"DMF"}, ""
        roles["MR"], roles["ML"] = roles["PL"], roles["A"]
        for role, name, slot in (
            ("F", "El-Hadji Diouf", "CF"), ("RW", "Ismaïla Sarr", "CF"), ("RB", "Antoine Mendy", "RMF"),
            ("LB", "El Hadji Malick Diouf", "CB"), ("LCB", "Moussa Niakhaté", "CB"), ("RCB", "Kalidou Koulibaly", "CB"),
        ):
            roles[role] = mapped_player(role, name, slot)
        players = defense.map_preset(roles, "3-1-4-2")
        self.assertEqual({name: (slot, x) for name, _, slot, x, _, _ in players}, {
            "GK": ("GK", 50), "El Hadji Malick Diouf": ("CB", 25), "Moussa Niakhaté": ("CB", 50),
            "Kalidou Koulibaly": ("CB", 75), "Pape Gueye": ("DMF", 50), "Lamine Camara": ("CMF", 61.5),
            "Ousseynou Fall Seck": ("CMF", 38.5), "Antoine Mendy": ("RMF", 84.6), "Sadio Mané": ("LMF", 15.4),
            "Ismaïla Sarr": ("CF", 61.5), "El-Hadji Diouf": ("CF", 38.5),
        })

    def test_midfielder_who_steps_up_keeps_their_side(self):
        import defensive_formation as defense

        slots = {slot for preset in defense.PRESETS.values() for slot, _, _ in preset}
        attack = (("Mané", "LWF"), ("Diouf", "CF"), ("Sarr", "RWF"), ("Ndiaye", "AMF"), ("Mendy", "GK"),
                  ("Malick", "LB"), ("Antoine", "RB"), ("Niakhaté", "CB"), ("Koulibaly", "CB"))
        for camara, gueye in (("right", "left"), ("left", "right")):
            starters = [{"name": name, "slot": slot, "pos": slot, "rating": 80}
                        for name, slot in (*attack, ("Camara", "CMF"), ("Gueye", "DMF"))]
            sides = {"Niakhaté": "left", "Koulibaly": "right", "Camara": camara, "Gueye": gueye}
            roles = {role: (name, slot, slots, style) for role, (name, slot, _, style)
                     in defense.lineup(starters, sides, {}, {}, str).items()}
            for preset in ("4-1-2-3", "4-3-3", "4-1-4-1", "3-1-4-2", "5-3-2"):
                with self.subTest(preset=preset, camara=camara):
                    x = {name: x for name, _, _, x, _, _ in defense.map_preset(roles, preset)}
                    self.assertEqual(x["Gueye"], 50)
                    self.assertEqual(x["Camara"] > 50, camara == "right")
                    self.assertEqual(x["Ndiaye"] > 50, camara == "left")

    def test_japan_4213_observed_preset_transitions(self):
        import defensive_formation as defense

        roles = self.roles(("Daichi", "Gaku", "Hasebe"), ("Inui", "Nagai"))
        names = {"F": "Ayase", "LB": "Yuto", "RB": "Sakai", "LCB": "Ito", "RCB": "Yuji"}
        fully_proficient = {slot for preset in defense.PRESETS.values() for slot, _, _ in preset}
        roles = {role: (names.get(role, name), attack, fully_proficient, style)
                 for role, (name, attack, _, style) in roles.items()}
        confirmed = {
            "4-3-1-2": {"Inui": ("CF", 38.5), "Ayase": ("CF", 61.5), "Nagai": ("AMF", 50)},
            "4-2-3-1": {"Inui": ("LMF", 15.4), "Nagai": ("RMF", 84.6),
                        "Gaku": ("DMF", 38.5), "Hasebe": ("DMF", 61.5)},
            "4-1-4-1": {"Gaku": ("CMF", 38.5), "Daichi": ("CMF", 61.5),
                        "Inui": ("LMF", 15.4), "Nagai": ("RMF", 84.6)},
            "4-1-2-3": {"Gaku": ("AMF", 34.6), "Daichi": ("AMF", 65.4), "Hasebe": ("DMF", 50)},
            "3-2-4-1": {"Daichi": ("AMF", 35.6), "Nagai": ("AMF", 64.4),
                        "Gaku": ("DMF", 38.5), "Hasebe": ("DMF", 61.5)},
            "5-3-2": {"Inui": ("LB", 11.5), "Sakai": ("RB", 88.5), "Yuto": ("CB", 29.8),
                      "Ito": ("CB", 50), "Yuji": ("CB", 70.2), "Gaku": ("CMF", 26.9),
                      "Daichi": ("CMF", 73.1), "Ayase": ("CF", 38.5), "Nagai": ("CF", 61.5)},
            "5-2-2-1": {"Inui": ("LMF", 19.2), "Nagai": ("RMF", 80.8), "Gaku": ("DMF", 38.5),
                        "Daichi": ("DMF", 61.5), "Yuto": ("LB", 11.5), "Ito": ("CB", 29.8),
                        "Yuji": ("CB", 50), "Hasebe": ("CB", 70.2), "Sakai": ("RB", 88.5)},
            "5-2-1-2": {"Ayase": ("CF", 38.5), "Nagai": ("CF", 61.5), "Daichi": ("AMF", 50),
                        "Gaku": ("DMF", 38.5), "Hasebe": ("DMF", 61.5), "Inui": ("LB", 11.5),
                        "Sakai": ("RB", 88.5), "Yuto": ("CB", 29.8), "Ito": ("CB", 50), "Yuji": ("CB", 70.2)},
        }
        for preset, expected in confirmed.items():
            with self.subTest(preset=preset):
                mapped = {name: (slot, x) for name, _, slot, x, _, _ in defense.map_preset(roles, preset)}
                self.assertEqual({name: mapped[name] for name in expected}, expected)

    def test_england_4231_observed_preset_transitions(self):
        import defensive_formation as defense

        roles = self.roles(("Bellingham", "Rice", "Anderson"), ("Scholes", "Palmer"), "RMF")
        names = {"F": "Owen", "LB": "O’Reilly", "RB": "White", "LCB": "Campbell", "RCB": "Cahill"}
        positions = {slot for preset in defense.PRESETS.values() for slot, _, _ in preset}
        roles = {role: (names.get(role, name), attack, positions, style)
                 for role, (name, attack, _, style) in roles.items()}
        confirmed = {
            "4-2-1-3": {"Scholes": ("LWF", 19.2), "Palmer": ("RWF", 80.8),
                        "Rice": ("DMF", 38.5), "Anderson": ("DMF", 61.5)},
            "4-3-3": {"Rice": ("CMF", 26.9), "Bellingham": ("CMF", 73.1),
                      "Scholes": ("LWF", 19.2), "Palmer": ("RWF", 80.8)},
            "3-4-3": {"Scholes": ("LWF", 19.2), "Palmer": ("RWF", 80.8), "O’Reilly": ("LMF", 15.4),
                      "White": ("RMF", 84.6), "Rice": ("CMF", 38.5), "Bellingham": ("CMF", 61.5),
                      "Campbell": ("CB", 25), "Cahill": ("CB", 50), "Anderson": ("CB", 75)},
            "3-2-4-1": {"Palmer": ("AMF", 64.4), "Bellingham": ("AMF", 35.6), "White": ("RMF", 86.5),
                        "Rice": ("DMF", 38.5), "Anderson": ("DMF", 61.5),
                        "O’Reilly": ("CB", 25), "Campbell": ("CB", 50), "Cahill": ("CB", 75)},
            "3-2-3-2": {"Bellingham": ("CF", 61.5), "Rice": ("AMF", 50), "Scholes": ("LMF", 13.5),
                        "White": ("RMF", 86.5), "Anderson": ("DMF", 38.5), "Palmer": ("DMF", 61.5),
                        "O’Reilly": ("CB", 25), "Campbell": ("CB", 50), "Cahill": ("CB", 75)},
            "5-3-2": {"Bellingham": ("CF", 61.5), "Rice": ("CMF", 26.9), "Palmer": ("CMF", 73.1),
                      "Scholes": ("LB", 11.5), "White": ("RB", 88.5),
                      "O’Reilly": ("CB", 29.8), "Campbell": ("CB", 50), "Cahill": ("CB", 70.2)},
            "5-2-2-1": {"Bellingham": ("DMF", 38.5), "Anderson": ("DMF", 61.5),
                        "Campbell": ("CB", 29.8), "Rice": ("CB", 50), "Cahill": ("CB", 70.2)},
            "5-2-1-2": {"Bellingham": ("CF", 61.5), "Rice": ("AMF", 50), "Anderson": ("DMF", 38.5),
                        "Palmer": ("DMF", 61.5), "Scholes": ("LB", 11.5),
                        "O’Reilly": ("CB", 29.8), "Campbell": ("CB", 50), "Cahill": ("CB", 70.2)},
        }
        for preset, expected in confirmed.items():
            with self.subTest(preset=preset):
                players = defense.map_preset(roles, preset, "4-2-3-1")
                mapped = {name: (slot, x) for name, _, slot, x, _, _ in players}
                self.assertEqual({name: mapped[name] for name in expected}, expected)


class SquadFileTacticsTests(unittest.TestCase):
    def test_only_squads_that_match_the_published_starters_are_updated(self):
        def place(squad, name):
            return {"squad": squad, "section": "starters", "slot": "CF", "player": name, "position": "CF",
                    "rating": 80.0, "number": 9}

        manager = {"name": "Mikel Arteta", "playstyle": "Overload", "proficiency": 90,
                   "links": [{"name": "Pass C", "center": "Ten", "key": "Nine"}]}
        country = {"id": "spain", "managers": {"first": manager, "second": manager},
                   "tactics": {"first": {"captain": "Nine"}, "second": {"captain": "Old"}},
                   "players": [{"name": name, "slot": "CF", "squad": squad, "section": "starters"}
                               for squad, name in (("first", "Nine"), ("second", "Old"))]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "spain.txt"
            path.write_text(squadfile.dump([place("first", "Nine"), place("second", "New")]), encoding="utf-8")
            squad_tactics.save_to_squad_files([country], lambda _: path)
            self.assertEqual(squadfile.tactics(path.read_text(encoding="utf-8")), {"first": [
                ("MANAGER", "Mikel Arteta"), ("PLAYSTYLE", "Overload 90"), ("CAPTAIN", "Nine"),
                ("LINK-UP", "Pass C: Ten → Nine")]})


class AttackBaseTests(unittest.TestCase):
    def test_4231_requires_both_wide_midfielders(self):
        left = player("Left", "LMF", 1)
        right = player("Right", "RMF", 2)
        striker = player("Forward", "SS", 3)
        self.assertEqual(squad_tactics.attack_base([left, right, striker]), "4-2-3-1")
        self.assertEqual(squad_tactics.attack_base([left, {**right, "slot": "RWF"}, striker]), "4-2-1-3")
