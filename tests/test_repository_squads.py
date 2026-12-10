import glob
import os
import shutil
import sqlite3
import tempfile
import unittest

from gameplan.data import load_roles
from gameplan.render import render_squads
from gameplan.squads import draft_squads
from tests.support import ROOT

DB = ROOT / "pes.db"


@unittest.skipUnless(DB.exists(), "pes.db not present")
class RepositorySquadsTest(unittest.TestCase):
    def test_every_committed_squad_file_is_reproduced_from_pes_db(self):
        tmp = tempfile.mkdtemp(prefix="efootball-db-")
        copy = os.path.join(tmp, "pes.db")
        shutil.copy(DB, copy)
        conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
        try:
            mismatched = []
            checked = 0
            for players_file in sorted(glob.glob(str(ROOT / "nations" / "*" / "*" / "*_players.txt"))):
                folder = os.path.dirname(players_file)
                country = os.path.basename(folder)
                group = os.path.basename(os.path.dirname(folder))
                squad_file = os.path.join(folder, f"{country}.txt")
                if not os.path.exists(squad_file):
                    continue
                with open(squad_file, encoding="utf-8") as fh:
                    expected = fh.read()
                drafted = render_squads(draft_squads(conn, load_roles(conn, country), group), group)
                checked += 1
                if drafted != expected:
                    mismatched.append(f"{group}/{country}")
            self.assertGreater(checked, 0)
            self.assertEqual(mismatched, [])
        finally:
            conn.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
