import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import nations, playerfile
from common.db import create_game_data_table
from common.paths import DB_PATH
from jersey_fetch.names import nation_labels_equivalent, normalize_name
from jersey_fetch.players_file import country_display_name
from jersey_fetch.storage import get_manual_override as jersey_override
from jersey_fetch.text_utils import levenshtein

def init_db(conn):
    cur = conn.cursor()
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'game_data'"
    )
    has_table = cur.fetchone() is not None
    legacy = cur.execute("SELECT 1 FROM sqlite_master WHERE name='game_data_legacy' AND type='table'").fetchone()
    columns = {row[1] for row in cur.execute("PRAGMA table_info(game_data)")}
    if "country" in columns and not legacy:
        return
    cur.execute("SAVEPOINT migrate_game_data")
    try:
        if has_table and "country" not in columns:
            if legacy:
                raise ValueError("Both unscoped game_data and game_data_legacy exist")
            cur.execute("ALTER TABLE game_data RENAME TO game_data_legacy")
            legacy = True
        create_game_data_table(conn)
        if legacy:
            cur.execute("""
                INSERT INTO game_data (country, player_id, position, rating, recent,
                                       card_type, proficient_positions, semiproficient_positions)
                SELECT '__legacy__', player_id, position, rating, recent, card_type,
                       proficient_positions, semiproficient_positions FROM game_data_legacy
            """)
            cur.execute("DROP TABLE game_data_legacy")
    except BaseException:
        cur.execute("ROLLBACK TO migrate_game_data")
        raise
    finally:
        cur.execute("RELEASE migrate_game_data")


def load_player_id_map(conn):
    cur = conn.cursor()
    cur.execute("SELECT player_id, name FROM players")
    by_name = {}
    for pid, name in cur.fetchall():
        key = normalize_name(name)
        by_name.setdefault(key, set()).add(str(pid))
    mapping = {}
    ambiguous = set()
    for key, pids in by_name.items():
        if len(pids) == 1:
            mapping[key] = next(iter(pids))
        else:
            ambiguous.add(key)
    return mapping, ambiguous


def get_manual_override(country_name, player_name, position=None):
    override = jersey_override(country_name, player_name, position)
    return override["player_id"] if override else None


def jersey_history_matches_country(conn, player_id, country_label):
    rows = conn.execute(
        "SELECT DISTINCT country FROM jersey WHERE player_id = ? AND country IS NOT NULL",
        (str(player_id),),
    ).fetchall()
    if not rows:
        return True, []
    countries = sorted({row[0] for row in rows})
    return any(nation_labels_equivalent(country_label, item) for item in countries), countries


def resolve_row_id(conn, country, row, name_map, ambiguous_names, line_number):
    name = row["name"]
    override = get_manual_override(country, name, row["position"])
    if override:
        return str(override)
    key = normalize_name(name)
    if key in ambiguous_names:
        raise ValueError(f"Line {line_number}: ambiguous player name '{name}'")
    player_id = name_map.get(key)
    if player_id is None:
        distances = [(levenshtein(key, candidate), pid) for candidate, pid in name_map.items()]
        nearest = min((distance for distance, _ in distances), default=3)
        ids = {pid for distance, pid in distances if distance == nearest and nearest <= 2}
        if len(ids) != 1:
            raise ValueError(f"Line {line_number}: no unique player_id for '{name}'")
        player_id = ids.pop()
    matches, countries = jersey_history_matches_country(conn, player_id, country_display_name(country))
    if not matches:
        raise ValueError(f"Line {line_number}: '{name}' has jersey history for {', '.join(countries)} only")
    return str(player_id)


def replace_country_game_data(conn, country_name, rows):
    savepoint = "replace_country_game_data"
    conn.execute(f"SAVEPOINT {savepoint}")
    try:
        conn.execute("DELETE FROM game_data WHERE country = ?", (country_name,))
        conn.executemany(
            """
            INSERT INTO game_data
                (country, player_id, position, rating, recent, card_type,
                 proficient_positions, semiproficient_positions)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.execute(f"RELEASE SAVEPOINT {savepoint}")
    except Exception:
        conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def prepare_rows(conn, country, rows):
    name_map, ambiguous_names = load_player_id_map(conn)
    if not name_map:
        print("Warning: 'players' table is empty; cannot map names to player_ids.")
    prepared, errors, first_line = [], [], {}
    for row in rows:
        try:
            player_id = resolve_row_id(conn, country, row, name_map, ambiguous_names, row["line"])
        except ValueError as exc:
            errors.append(str(exc))
            continue
        key = (player_id, row["position"])
        if key in first_line:
            errors.append(f"Lines {first_line[key]} and {row['line']} resolve to player {player_id} at {key[1]}")
            continue
        first_line[key] = row["line"]
        prepared.append((country, player_id, row["position"], row["rating"], 1 if row["recent"] else 0,
                         row["card_type"], row["proficient_positions"], row["semiproficient_positions"]))
    return prepared, errors


def load_country(country):
    country = nations.slug(country)
    try:
        rows, errors = playerfile.read(nations.players_path(country)), []
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from exc
    except playerfile.FormatError as exc:
        rows, errors = [], str(exc).splitlines()
    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        init_db(conn)
        prepared = []
        if not errors:
            prepared, errors = prepare_rows(conn, country, rows)
        if errors:
            print(f"  {'game data':<10} validation failed; existing rows left unchanged")
            for message in errors:
                print(f"  {'':<10} ! {message}")
            raise SystemExit(1)
        replace_country_game_data(conn, country, prepared)
        print(f"  {'game data':<10} {len(prepared)} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    from common import runlock
    runlock.hold()
    load_country(sys.argv[1] if len(sys.argv) > 1 else "belgium")
