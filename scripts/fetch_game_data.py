import math
import os
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jersey_fetch.names import nation_labels_equivalent, normalize_name
from jersey_fetch.players_file import country_display_name, resolve_players_file
from jersey_fetch.storage import get_manual_override as jersey_override
from jersey_fetch.text_utils import levenshtein

DB_PATH = str(ROOT / "pes.db")
VALID_POSITIONS = frozenset(
    {"GK", "CB", "LB", "RB", "LWB", "RWB", "DMF", "CMF", "AMF",
     "LMF", "RMF", "LWF", "RWF", "SS", "CF"}
)

def create_game_data_table(conn):
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS game_data (
            country TEXT NOT NULL,
            player_id TEXT NOT NULL,
            position TEXT NOT NULL,
            rating REAL,
            recent INTEGER,
            card_type TEXT,
            proficient_positions TEXT,
            semiproficient_positions TEXT,
            PRIMARY KEY (country, player_id, position)
        )
        """
    )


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
    matches, nations = jersey_history_matches_country(conn, player_id, country_display_name(country))
    if not matches:
        raise ValueError(f"Line {line_number}: '{name}' has jersey history for {', '.join(nations)} only")
    return str(player_id)


def parse_positions_list(raw):
    m = re.search(r"\[(.*)\]", raw)
    if not m:
        return ""
    inside = m.group(1).strip()
    if not inside:
        return ""
    parts = [p.strip() for p in inside.split(",") if p.strip()]
    return ",".join(position.upper() for position in parts)


def parse_line(line, line_no):
    original = line
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 5:
        return False, {"error": f"Line {line_no}: too few comma-separated fields ({len(parts)}): {original}"}

    name = parts[0]
    main_pos = parts[1]
    if not name:
        return False, {"error": f"Line {line_no}: player name is empty: {original}"}
    if main_pos.upper() not in VALID_POSITIONS:
        return False, {"error": f"Line {line_no}: invalid main position '{main_pos}': {original}"}

    try:
        rating = float(parts[2])
    except ValueError:
        return False, {"error": f"Line {line_no}: invalid rating '{parts[2]}': {original}"}
    if not math.isfinite(rating) or rating < 0:
        return False, {"error": f"Line {line_no}: rating must be a finite non-negative value: {original}"}

    tail = ",".join(parts[3:]).strip()

    bracket_matches = list(re.finditer(r"\[[^\]]*\]", tail))
    if len(bracket_matches) != 2:
        return False, {"error": f"Line {line_no}: expected two bracketed position lists: {original}"}

    prof_span = bracket_matches[0].span()
    semi_span = bracket_matches[1].span()

    flags_part = tail[: prof_span[0]].strip().strip(",")
    prof_raw = tail[prof_span[0] : prof_span[1]]
    semi_raw = tail[semi_span[0] : semi_span[1]]

    prof_positions = parse_positions_list(prof_raw)
    semi_positions = parse_positions_list(semi_raw)
    for label, positions in (("proficient", prof_positions), ("semiproficient", semi_positions)):
        invalid = [pos for pos in positions.split(",") if pos and pos not in VALID_POSITIONS]
        if invalid:
            return False, {
                "error": f"Line {line_no}: invalid {label} position(s) {', '.join(invalid)}: {original}"
            }

    flag_tokens = [t.strip() for t in flags_part.split(",") if t.strip()]
    recent = None
    card_type = ""
    for tok in flag_tokens:
        low = tok.lower()
        if low == "true":
            recent = True
        elif low == "false":
            recent = False
        else:
            if not card_type:
                card_type = tok

    if recent is None:
        return False, {"error": f"Line {line_no}: could not determine recent flag (True/False): {original}"}
    if not card_type:
        card_type = "Unknown"

    return True, {
        "name": name,
        "position": main_pos.upper(),
        "rating": rating,
        "recent": recent,
        "card_type": card_type,
        "proficient_positions": prof_positions,
        "semiproficient_positions": semi_positions,
    }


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


def main():
    country_folder = sys.argv[1] if len(sys.argv) > 1 else "belgium"
    txt_path = resolve_players_file(country_folder)
    country_name = os.path.basename(os.path.normpath(country_folder.strip()))
    if not os.path.exists(txt_path):
        print(f"Players file not found: {txt_path}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        init_db(conn)
        name_map, ambiguous_names = load_player_id_map(conn)
        if not name_map:
            print("Warning: 'players' table is empty; cannot map names to player_ids.")

        weird_lines = []

        with open(txt_path, "r", encoding="utf-8") as f:
            lines = [ln.rstrip("\n") for ln in f]

        prepared_rows = []
        first_line = {}

        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue

            ok, data = parse_line(stripped, idx)
            if not ok:
                weird_lines.append(data["error"])
                continue

            try:
                player_id = resolve_row_id(conn, country_name, data, name_map, ambiguous_names, idx)
            except ValueError as exc:
                weird_lines.append(str(exc))
                continue

            key = (player_id, data["position"])
            if key in first_line:
                weird_lines.append(f"Lines {first_line[key]} and {idx} resolve to player {player_id} at {key[1]}")
                continue
            first_line[key] = idx
            prepared_rows.append((
                country_name,
                player_id,
                data["position"],
                data["rating"],
                1 if data["recent"] else 0,
                data["card_type"],
                data["proficient_positions"],
                data["semiproficient_positions"],
            ))

        has_player_lines = any(ln.strip() and not ln.strip().startswith("#") for ln in lines)
        if not prepared_rows and has_player_lines:
            weird_lines.append("No valid player rows were found; refusing to replace existing database rows.")

        if weird_lines:
            print(f"  {'game data':<10} validation failed; existing rows left unchanged")
            for msg in weird_lines:
                print(f"  {'':<10} ! {msg}")
            raise SystemExit(1)

        replace_country_game_data(conn, country_name, prepared_rows)
        print(f"  {'game data':<10} {len(prepared_rows)} rows")

    finally:
        conn.close()


if __name__ == "__main__":
    from common import runlock
    runlock.hold()
    main()
