import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from common import nations, playerfile, squadfile
from gameplan.data import load_roles
from gameplan.render import squad_rows
from gameplan.squads import draft_squads
from tests import ROOT

DB = ROOT / "pes.db"


class RepositoryFilesTest(unittest.TestCase):
    def test_every_ranked_nation_has_a_players_file_and_a_squad(self):
        listed = set(nations.groups())
        self.assertEqual({path.stem for path in nations.PLAYERS_DIR.glob("*.csv")} - {"_reserve"}, listed)
        self.assertEqual({path.stem for path in nations.SQUADS_DIR.glob("*.txt")}, listed)

    def test_every_players_file_is_valid(self):
        errors = {path.name: found for path in nations.PLAYERS_DIR.glob("*.csv")
                  if (found := playerfile.scan(path.read_text(encoding="utf-8"))[1])}
        self.assertEqual(errors, {})

    @unittest.skipUnless(DB.exists(), "pes.db not present")
    def test_every_committed_squad_file_is_reproduced_from_pes_db(self):
        with tempfile.TemporaryDirectory(prefix="efootball-db-") as folder:
            copy = Path(folder) / "pes.db"
            shutil.copy(DB, copy)
            conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
            try:
                mismatched = []
                for nation, group in nations.groups().items():
                    text = nations.squad_path(nation).read_text(encoding="utf-8")
                    rows = squad_rows(draft_squads(conn, load_roles(conn, nation), group))
                    if squadfile.dump(rows, squadfile.tactics(text)) != text:
                        mismatched.append(nation)
            finally:
                conn.close()
        self.assertEqual(mismatched, [])


if __name__ == "__main__":
    unittest.main()
