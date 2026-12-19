import json
import sqlite3
from collections import Counter

import cachedb
from common import nations, playerfile
from common.paths import DB_PATH, ROOT
from efootball_build import norm as _norm


CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"


def load_standard_rows(country):
    return [row for row in playerfile.read(nations.players_path(country)) if row["card_type"] == "Standard"]


def file_names(country, fallback=()):
    try:
        rows = playerfile.read(nations.players_path(country))
    except OSError:
        rows = fallback
    return dict(Counter(_norm(row["name"]) for row in rows))


def load_card_cache():
    try:
        with open(CARD_CACHE_PATH, encoding="utf-8") as fh:
            return json.load(fh).get("cards", {})
    except (OSError, ValueError):
        return {}


def load_aliases(country):
    try:
        with open(CARD_NAMES_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {_norm(k): v for k, v in (data.get(country) or {}).items()}


def set_player_name(pid, name):
    conn = sqlite3.connect(DB_PATH, timeout=600)
    try:
        with conn:
            if conn.execute("SELECT 1 FROM players WHERE player_id = ?", (str(pid),)).fetchone():
                conn.execute("UPDATE players SET name = ? WHERE player_id = ?", (name, str(pid)))
            else:
                conn.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (str(pid), name))
    finally:
        conn.close()


def load_pending():
    return cachedb.pending_all()


def save_pending(data):
    cachedb.pending_replace(data)
