import json
import sqlite3

import cachedb
from common.paths import DB_PATH, ROOT
from efootball_build import norm as _norm
from fetch_game_data import parse_line, resolve_players_file


CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"


def load_standard_rows(country):
    rows = []
    with open(resolve_players_file(country), encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            ok, data = parse_line(text, n)
            if not ok:
                raise ValueError(data["error"])
            if data["card_type"] == "Standard":
                rows.append({**data, "line": n})
    return rows


def file_names(country, fallback=()):
    names = []
    try:
        with open(resolve_players_file(country), encoding="utf-8") as fh:
            for n, line in enumerate(fh, start=1):
                text = line.strip()
                if text and not text.startswith("#"):
                    ok, data = parse_line(text, n)
                    if ok:
                        names.append(data["name"])
    except OSError:
        names = [r["name"] for r in fallback]
    counts = {}
    for name in names:
        counts[_norm(name)] = counts.get(_norm(name), 0) + 1
    return counts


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
