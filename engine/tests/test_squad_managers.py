import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import squad_managers


def manager(name, links, **proficiency):
    return {"name": name, "links": links,
            "proficiency": {style: proficiency.get(style, 50)
                            for style, _ in squad_managers.PLAYSTYLES}}


PASS = {"name": "Breakthrough Pass D", "center": ["Creative Playmaker", ["RWF"]],
        "key": ["Goal Poacher", ["CF"]]}
PRESS = {"name": "2-Man Press", "center": ["The Destroyer", ["CMF"]],
         "key": ["Destroyer", ["CMF"]]}


class SquadManagerTests(unittest.TestCase):
    def test_links_win_before_proficiency_and_need_distinct_starters(self):
        starters = [
            ("Winger", "RWF", {"creativeplaymaker"}),
            ("Striker", "CF", {"goalpoacher"}),
            ("First midfielder", "CMF", {"destroyer"}),
            ("Second midfielder", "CMF", {"destroyer"}),
        ]
        choices = [("1", manager("Single", [PASS], quickCounter=90)),
                   ("2", manager("Double", [PASS, PRESS], overload=89))]
        result = squad_managers.recommend(starters, choices)
        self.assertEqual(result["name"], "Double")
        self.assertEqual(len(result["links"]), 2)
        lone = squad_managers.recommend(starters[:-1], choices)
        self.assertEqual((lone["name"], [link["name"] for link in lone["links"]]), ("Double", [PASS["name"]]))

    def test_link_up_names_whoever_fills_one_end(self):
        winger, striker = ("Winger", "RWF", {"creativeplaymaker"}), ("Striker", "CF", {"goalpoacher"})
        for starters, expected in (([winger, striker], ("Winger", "Striker")), ([winger], ("Winger", None)),
                                   ([striker], (None, "Striker")), ([], (None, None))):
            with self.subTest(expected=expected):
                link = squad_managers.link_up(PASS, starters)
                self.assertEqual((link["center"], link["key"]), expected)
        lone = squad_managers.link_up(PRESS, [("Destroyer", "CMF", {"destroyer"})])
        self.assertEqual((lone["center"], lone["key"]), ("Destroyer", None))

    def test_half_filled_link_up_counts_half(self):
        def rule(center, key):
            return {"name": "Rule", "center": [center, ["RWF"]], "key": [key, ["CF"]]}

        starters = [("Winger", "RWF", {"creativeplaymaker"}), ("Striker", "CF", {"goalpoacher"})]
        half, other_half, empty = rule("Other", "Goal Poacher"), rule("Creative Playmaker", "Other"), rule("Other", "Other")
        choices = {"1.5": manager("1.5", [PASS, half], overload=80), "1": manager("1", [PASS, empty], overload=90),
                   "two halves": manager("two halves", [half, other_half], overload=95),
                   "2": manager("2", [PASS, PASS], overload=70)}

        def best(*names):
            return squad_managers.recommend(starters, [(str(i), choices[name]) for i, name in enumerate(names)])["name"]

        self.assertEqual(best("1", "1.5"), "1.5")
        self.assertEqual(best("1.5", "2"), "2")
        self.assertEqual(best("two halves", "1"), "1")

    def test_diagonal_long_pass_needs_opposite_flanks(self):
        rule = {"name": "Diagonal Long Pass B", "center": ["Creative Playmaker", ["LWF", "RWF"]],
                "key": ["Attacking Full-back", ["LB", "RB"]]}
        for wing in ("LWF", "RWF"):
            for back in ("LB", "RB"):
                with self.subTest(wing=wing, back=back):
                    link = squad_managers.link_up(rule, [("Winger", wing, {"creativeplaymaker"}),
                                                         ("Back", back, {"attackingfullback"})])
                    self.assertEqual((link["center"], link["key"]), ("Winger", "Back" if wing[0] != back[0] else None))
        both = [("Left", "LWF", {"creativeplaymaker"}), ("Right", "RWF", {"creativeplaymaker"}),
                ("Back", "LB", {"attackingfullback"})]
        self.assertEqual(squad_managers.link_up(rule, both)["center"], "Right")
        central = {**rule, "name": "Diagonal Long Pass A", "center": ["Creative Playmaker", ["AMF"]]}
        link = squad_managers.link_up(central, [("Ten", "AMF", {"creativeplaymaker"}), both[2]])
        self.assertEqual((link["center"], link["key"]), ("Ten", "Back"))

    def test_defensive_link_up_counts_only_when_the_defensive_formation_triggers_it(self):
        slots = ("GK", "LB", "RB", "CB", "CB", "CMF", "DMF", "AMF", "LWF", "RWF", "CF")

        def chosen(partner_style, partner_positions):
            players, details = [], {}
            for number, slot in enumerate(slots, start=1):
                style = {"RWF": "Creative Playmaker", "CF": "Goal Poacher"}.get(slot, "")
                defensive = {"CMF": "The Destroyer", "AMF": partner_style}.get(slot, "")
                positions = {"CMF": ["CMF"], "DMF": ["DMF"], "AMF": partner_positions}.get(slot, [slot])
                players.append({"name": f"P{number}", "squad": "first", "section": "starters", "slot": slot,
                                "pos": slot, "rating": 90, "card": f"/player_cards/{number}_l.png"})
                details[str(number)] = {"styles": [], "phaseStyles": [style, defensive], "pos": slot,
                                        "prof": positions, "foot": "Left foot" if slot == "CMF" else "Right foot"}
            half = {"name": "Half", "center": ["Goal Poacher", ["CF"]], "key": ["Other", ["AMF"]]}
            catalog = {"1": manager("Klopp", [PRESS, PASS], quickCounter=80),
                       "2": manager("Current", [PASS, half], quickCounter=90)}
            country = {"id": "test-nation", "players": players}
            squad_managers.attach_recommendations([country], details, catalog)
            return country["managers"]["first"], country["tactics"]["first"].get("defense")

        result, defense = chosen("The Destroyer", ["AMF", "CMF"])
        self.assertEqual(result["name"], "Klopp")
        self.assertEqual({result["linkUps"][0]["center"], result["linkUps"][0]["key"]}, {"P6", "P8"})
        self.assertEqual([link.get("defensive", False) for link in result["links"]], [True, False])
        self.assertEqual({p["name"] for p in defense["players"] if p["slot"] == "CMF"}, {"P6", "P8"})
        self.assertEqual(chosen("Other", ["AMF", "CMF"])[0]["name"], "Current")
        self.assertEqual(chosen("The Destroyer", ["AMF"])[0]["name"], "Current")

    def test_manager_is_not_used_before_the_thursday_of_its_release(self):
        catalog, releases = {"1": "Early", "2": "Released"}, {"1": "2026-12-31"}
        for day, expected in ((datetime(2026, 12, 30, 12), {"2"}), (datetime(2027, 1, 1, 12), {"1", "2"})):
            self.assertEqual(set(squad_managers.in_game(catalog, releases, day.timestamp())), expected)

    def test_equal_proficiency_favors_quick_counter(self):
        starters = [("Winger", "RWF", {"creativeplaymaker"}), ("Striker", "CF", {"goalpoacher"})]
        choices = [("1", manager("Quick Counter", [PASS], quickCounter=90, overload=90)),
                   ("2", manager("Overload", [PASS], overload=90))]
        result = squad_managers.recommend(starters, choices)
        self.assertEqual((result["name"], result["playstyle"]), ("Quick Counter", "Quick Counter"))

    def test_possession_ranks_between_overload_and_long_ball_counter(self):
        starters = [("Winger", "RWF", {"creativeplaymaker"}), ("Striker", "CF", {"goalpoacher"})]
        possession = ("1", manager("Possession", [PASS], quickCounter=89, possessionGame=90))
        counter = ("2", manager("Long Ball Counter", [PASS], longBallCounter=90))
        overload = ("3", manager("Overload", [PASS], overload=90))
        result = squad_managers.recommend(starters, [possession, counter])
        self.assertEqual((result["playstyle"], result["proficiency"]), ("Possession Game", 90))
        self.assertEqual(squad_managers.recommend(starters, [possession, overload])["playstyle"], "Overload")

    def test_starter_uses_lineup_slot_and_card_styles(self):
        winger = {"name": "Winger", "squad": "first", "section": "starters", "slot": "RWF",
                  "pos": "AMF", "card": "/player_cards/1_l.png"}
        striker = {"name": "Striker", "squad": "first", "section": "substitutes", "slot": "CF",
                   "pos": "CF", "card": "/player_cards/2_l.png"}
        countries = [{"id": "test-nation", "players": [winger, striker]}]
        catalog = {"1": manager("Manager", [PASS], quickCounter=90)}
        details = {"1": {"styles": ["Creative Playmaker"]}, "2": {"styles": ["Goal Poacher"]}}
        squad_managers.attach_recommendations(countries, details, catalog)
        self.assertEqual(countries[0]["managers"]["first"]["links"], [])
        striker["section"] = "starters"
        squad_managers.attach_recommendations(countries, details, catalog)
        self.assertEqual(countries[0]["managers"]["first"]["links"][0]["center"], "Winger")
        squad_managers.attach_recommendations(countries, {}, catalog)
        self.assertEqual(countries[0]["managers"]["first"]["unknownStarters"], 2)


    def test_catalog_reads_two_rules_and_preserves_cached_cards(self):
        first = str(squad_managers.FIRST_LINK_UP_CARD_ID)
        coach = {
            "id": int(first), "name": "New manager",
            "skills": {key: 90 for key, _ in squad_managers.PLAYSTYLES},
            "linkup": {"name": PASS["name"], "centerPiecePositions": [10], "keyManPositions": [12]},
            "linkup2": {"name": PRESS["name"], "centerPiecePositions": [5], "keyManPositions": [5]},
        }
        labels = [
            PASS["name"], "Center Piece", "Creative Playmaker", "RWF", "Key Man", "Goal Poacher", "CF",
            PRESS["name"], "Center Piece", "The Destroyer", "CMF", "Key Man", "Destroyer", "CMF",
        ]
        payload = json.dumps({"coach": coach}, separators=(",", ":"))
        page = (
            f'<script>self.__next_f.push([1,{json.dumps(payload)}])</script>'
            '<h2>Link-up</h2>' + "".join(f"<p>{label}</p>" for label in labels) + "<svg>"
        )

        def fetch(url):
            if url.endswith("sitemap.xml"):
                return "".join(f"<loc>https://efhub.com/managers/{card}</loc>" for card in ("3", "4", first, "17609374406360"))
            self.assertTrue(url.endswith(f"/{first}"))
            return page

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "manager_cards.json"
            cache_path.write_text('{"4": null}', encoding="utf-8")
            messages = []
            catalog = squad_managers.refresh(85, cache_path, fetch, log=messages.append)
            self.assertNotIn("3", catalog)
            self.assertNotIn("17609374406360", catalog)
            self.assertIsNone(catalog["4"])
            self.assertIn("Link-Up-era manager cards checked: 1/1", messages)
            self.assertEqual(catalog[first]["links"], [PASS, PRESS])
            self.assertEqual(json.loads(cache_path.read_text(encoding="utf-8")), catalog)

    def test_manager_discovery_runs_once_per_thursday_cache_week(self):
        requests = []

        def fetch(url):
            requests.append(url)
            return f"<loc>https://efhub.com/managers/{squad_managers.FIRST_LINK_UP_CARD_ID}</loc>"

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "manager_cards.json"
            cache_path.write_text(json.dumps({str(squad_managers.FIRST_LINK_UP_CARD_ID): None}), encoding="utf-8")

            for day in (17, 18, 23):
                squad_managers.refresh(85, cache_path, fetch, log=lambda _: None,
                                       now=datetime(2026, 12, day, 12).timestamp())
            self.assertEqual(requests, ["https://efhub.com/sitemap.xml"])
            squad_managers.refresh(85, cache_path, fetch, log=lambda _: None,
                                   now=datetime(2026, 12, 24, 12).timestamp())
            self.assertEqual(requests, ["https://efhub.com/sitemap.xml"] * 2)

    def test_only_the_named_nations_are_updated(self):
        def nation(name):
            return {"id": name, "players": [], "managers": "old"}

        with tempfile.TemporaryDirectory() as tmp:
            squads, catalog = Path(tmp) / "squads.json", Path(tmp) / "manager_cards.json"
            catalog.write_text("{}", encoding="utf-8")
            squads.write_text(json.dumps({"countries": [nation("brazil"), nation("senegal")]}), encoding="utf-8")
            squad_managers.publish(squads, catalog, nations=["senegal"])
            managers = {c["id"]: c["managers"] for c in json.loads(squads.read_text(encoding="utf-8"))["countries"]}
            self.assertEqual(managers, {"brazil": "old", "senegal": {}})
