import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import efootball_build
from common import playerfile
from jersey_fetch.names import normalize_name
from jersey_fetch.storage import get_manual_override


class SharedNameTests(unittest.TestCase):
    def test_history_of_a_shared_name_follows_the_position(self):
        rows = [{"name": "Idrissa Gueye", "pos": "DMF"}, {"name": "Idrissa Gueye", "pos": "CF"}]
        names = [row["name"] for row in efootball_build.split_shared_names("senegal", rows)]
        self.assertEqual(names, ["Idrissa Gana Gueye", "Idrissa Gueye"])
        self.assertEqual(efootball_build.split_shared_names("ghana", rows), rows)

    def test_no_players_file_gives_one_name_to_two_pinned_players(self):
        shared = []
        for path in sorted((ROOT.parent / "players").glob("[!_]*.csv")):
            ids = {}
            for row in playerfile.read(path):
                pin = get_manual_override(path.stem, row["name"], row["position"])
                if pin:
                    ids.setdefault(normalize_name(row["name"]), set()).add(pin["player_id"])
            shared += [(path.stem, name) for name, pids in ids.items() if len(pids) > 1]
        self.assertEqual(shared, [])


if __name__ == "__main__":
    unittest.main()
