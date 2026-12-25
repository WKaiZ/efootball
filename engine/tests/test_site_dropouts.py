import unittest

import efootball_build as build

ART = "https://img.test/lwf.png"


def drop(**changes):
    return {"name": "Gabriel Martinelli", "pos": "LWF", "rating": 77.27, "dropped": "2026-12-17", **changes}


def snap(day, rating, card_type, **extra):
    return {"d": day, "a": [], "p": [rating, card_type, False] if rating else None, **extra}


class DroppedCardsTest(unittest.TestCase):
    def add(self, history, published=None, cached=lambda *card: None, **changes):
        d = drop(**changes)
        build.add_dropped_cards("brazil", [d], {"Gabriel Martinelli": history}, published or {}, cached)
        return d["card_type"], d["card"]

    def test_type_is_the_one_held_before_leaving(self):
        history = {"LWF": [snap("2026-03-22", 95.98, "Highlight"), snap("2026-12-08", 77.27, "Standard"),
                           snap("2026-12-17", None, None)],
                   "AMF": [snap("2026-06-30", 94.02, "Highlight")]}
        self.assertEqual(self.add(history), ("Standard", None))
        self.assertEqual(self.add(history, dropped="2026-04-30"), ("Highlight", None))

    def test_type_is_found_after_the_card_changed_position(self):
        history = {"AMF": [snap("2026-06-30", 94.02, "Highlight", pos="LWF"), snap("2026-12-17", 80.0, "Standard", pos="AMF")]}
        self.assertEqual(self.add(history)[0], "Highlight")

    def test_art_stays_after_the_card_left_the_pool(self):
        squads = {"countries": [{"id": "brazil", "dropouts": [], "players": [drop(card=ART)]}]}
        self.assertEqual(self.add({}, build.published_cards(squads))[1], ART)
        squads = {"countries": [{"id": "brazil", "dropouts": [drop(card=ART)], "players": []}]}
        self.assertEqual(self.add({}, build.published_cards(squads))[1], ART)
        self.assertIsNone(self.add({}, build.published_cards(squads), rating=78.1)[1])

    def test_cached_art_comes_first(self):
        self.assertEqual(self.add({}, {("brazil", "gabriel martinelli", "LWF", "77.27"): ART}, lambda *card: "new")[1], "new")

    def test_positions_are_those_of_the_card_held_before_leaving(self):
        def pool(prof, semi, **changes):
            return [{"name": "Gabriel Martinelli", "pos": "LWF", "prof": prof, "semi": semi, **changes}]

        texts = [("2026-12-17", pool("LWF", "")), ("2026-12-08", pool("LWF,LMF", "CF")),
                 ("2026-12-01", pool("LWF,RWF", "SS"))]
        kept, unknown = drop(), drop(pos="CF")
        build.add_dropped_positions([kept, unknown], texts)
        self.assertEqual((kept["prof"], kept["semi"]), ("LWF,LMF", "CF"))
        self.assertNotIn("prof", unknown)


if __name__ == "__main__":
    unittest.main()
