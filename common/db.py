PLAYERS_TABLE = """
CREATE TABLE IF NOT EXISTS players (
    player_id TEXT PRIMARY KEY,
    name TEXT NOT NULL
)
"""

JERSEY_TABLE = """
CREATE TABLE IF NOT EXISTS jersey (
    player_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    season TEXT,
    country TEXT,
    number INTEGER,
    PRIMARY KEY (player_id, idx)
)
"""

GAME_DATA_TABLE = """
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


def create_player_tables(conn):
    conn.execute(PLAYERS_TABLE)
    conn.execute(JERSEY_TABLE)


def create_game_data_table(conn):
    conn.execute(GAME_DATA_TABLE)


def create_tables(conn):
    create_player_tables(conn)
    create_game_data_table(conn)
