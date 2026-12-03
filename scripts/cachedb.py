import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[1] / "pes.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pesdb_list (
    list_key TEXT PRIMARY KEY,
    pages INTEGER NOT NULL,
    truncated INTEGER NOT NULL,
    fetched_at REAL NOT NULL,
    nation_id TEXT
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pesdb_list_card (
    list_key TEXT NOT NULL,
    idx INTEGER NOT NULL,
    card_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    pos TEXT NOT NULL,
    ovr INTEGER NOT NULL,
    max INTEGER NOT NULL,
    PRIMARY KEY (list_key, idx)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS efhub_card (
    card_id TEXT PRIMARY KEY,
    rating REAL NOT NULL,
    ovr INTEGER,
    t TEXT NOT NULL,
    prof TEXT,
    semi TEXT,
    club TEXT,
    has_identity INTEGER NOT NULL DEFAULT 0,
    age INTEGER,
    height INTEGER,
    pesdb_pos TEXT,
    pesdb_ovr INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS standard_tm (
    card_id TEXT PRIMARY KEY,
    nation TEXT,
    name TEXT,
    pos TEXT,
    status TEXT,
    tm_id TEXT,
    how TEXT,
    note TEXT,
    t TEXT,
    club_ok INTEGER,
    club_rejected INTEGER,
    numbers TEXT
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tm_club (
    tm_id TEXT PRIMARY KEY,
    club TEXT NOT NULL,
    t TEXT NOT NULL,
    profile INTEGER,
    name TEXT,
    full_name TEXT,
    age INTEGER,
    height INTEGER,
    loan_from TEXT,
    history_t TEXT
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tm_club_history (
    tm_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    club TEXT NOT NULL,
    club_id TEXT NOT NULL,
    left_on TEXT NOT NULL,
    type TEXT NOT NULL,
    PRIMARY KEY (tm_id, idx)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tm_club_search (
    search_key TEXT PRIMARY KEY,
    club_id TEXT NOT NULL,
    name TEXT NOT NULL,
    reserve_id TEXT,
    reserve_name TEXT,
    t TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tm_squad (
    club_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    t TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tm_squad_player (
    club_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    tm_id TEXT NOT NULL,
    name TEXT NOT NULL,
    born TEXT,
    age INTEGER,
    height INTEGER,
    pos TEXT,
    nations TEXT NOT NULL,
    PRIMARY KEY (club_id, idx)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS club_alias_candidate (
    card_club TEXT NOT NULL,
    idx INTEGER NOT NULL,
    tm_id TEXT NOT NULL,
    basis TEXT,
    cards TEXT NOT NULL,
    clubs TEXT NOT NULL,
    PRIMARY KEY (card_club, idx)
);
CREATE TABLE IF NOT EXISTS standard_pending (
    country TEXT NOT NULL,
    idx INTEGER NOT NULL,
    t TEXT NOT NULL,
    target TEXT NOT NULL,
    PRIMARY KEY (country, idx)
) WITHOUT ROWID;
"""

TABLES = ("pesdb_list", "pesdb_list_card", "efhub_card", "standard_tm", "tm_club", "tm_club_history",
          "tm_club_search", "tm_squad", "tm_squad_player", "club_alias_candidate", "standard_pending")

_lock = threading.RLock()
_conn = None


def connect():
    global _conn
    with _lock:
        if _conn is None:
            conn = sqlite3.connect(DB_PATH, timeout=60, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.executescript(SCHEMA)
            _conn = conn
        return _conn


def _rows(sql, params=()):
    with _lock:
        return connect().execute(sql, params).fetchall()


def _row(sql, params=()):
    with _lock:
        return connect().execute(sql, params).fetchone()


@contextmanager
def _write():
    with _lock:
        conn = connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


def _dump(value):
    return json.dumps(value, ensure_ascii=False)


def _join(positions):
    return None if positions is None else ",".join(positions)


def _split(text):
    return None if text is None else [p for p in text.split(",") if p]


def _flag(value):
    return None if value is None else int(bool(value))


def _encode(entry, fields, where):
    unknown = set(entry) - set(fields)
    if unknown:
        raise KeyError(f"{where}: no column for {sorted(unknown)}")
    out = {}
    for key, (column, encode, _decode) in fields.items():
        value = entry.get(key)
        out[column] = None if value is None else encode(value)
    return out


def _decode(row, fields):
    entry = {}
    for key, (column, _encode, decode) in fields.items():
        value = row[column]
        if value is not None:
            entry[key] = decode(value)
    return entry


def _same(value):
    return value


def _insert(conn, table, values):
    columns = list(values)
    conn.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                 [values[c] for c in columns])


PESDB_CARD = {"id": ("card_id", _same, _same), "name": ("name", _same, _same), "type": ("type", _same, _same),
              "pos": ("pos", _same, _same), "ovr": ("ovr", _same, _same), "max": ("max", _same, _same)}
PESDB_LIST = {"pages": ("pages", _same, _same), "truncated": ("truncated", _flag, bool),
              "fetched_at": ("fetched_at", _same, _same), "nation_id": ("nation_id", _same, _same)}


def pesdb_list_get(key):
    r = _row("SELECT * FROM pesdb_list WHERE list_key = ?", (key,))
    if r is None:
        return None
    cards = [_decode(c, PESDB_CARD)
             for c in _rows("SELECT * FROM pesdb_list_card WHERE list_key = ? ORDER BY idx", (key,))]
    return {"cards": cards, **_decode(r, PESDB_LIST)}


def pesdb_lists(prefix=""):
    heads = _rows("SELECT * FROM pesdb_list WHERE substr(list_key, 1, ?) = ? ORDER BY list_key",
                  (len(prefix), prefix))
    if not heads:
        return {}
    cards = {}
    for r in _rows("SELECT * FROM pesdb_list_card WHERE substr(list_key, 1, ?) = ? ORDER BY list_key, idx",
                   (len(prefix), prefix)):
        cards.setdefault(r["list_key"], []).append(_decode(r, PESDB_CARD))
    return {r["list_key"]: {"cards": cards.get(r["list_key"], []), **_decode(r, PESDB_LIST)} for r in heads}


def pesdb_list_stamp():
    r = _row("SELECT COUNT(*), MAX(fetched_at) FROM pesdb_list")
    return tuple(r)


def pesdb_list_put(key, entry):
    head = {k: v for k, v in entry.items() if k != "cards"}
    with _write() as conn:
        _insert(conn, "pesdb_list", {"list_key": key, **_encode(head, PESDB_LIST, f"pesdb list {key}")})
        conn.execute("DELETE FROM pesdb_list_card WHERE list_key = ?", (key,))
        for idx, card in enumerate(entry.get("cards") or []):
            _insert(conn, "pesdb_list_card",
                    {"list_key": key, "idx": idx, **_encode(card, PESDB_CARD, f"pesdb list {key} card")})


def _rating_text(value):
    return f"{value:.2f}"


EFHUB = {"rating": ("rating", float, _rating_text), "ovr": ("ovr", _same, _same), "t": ("t", _same, _same),
         "prof": ("prof", _join, _split), "semi": ("semi", _join, _split), "club": ("club", _same, _same),
         "pesdb_pos": ("pesdb_pos", _same, _same), "pesdb_ovr": ("pesdb_ovr", _same, _same)}
IDENTITY = ("age", "height")


def _efhub_entry(r):
    entry = _decode(r, EFHUB)
    if r["has_identity"]:
        entry["age"], entry["height"] = r["age"], r["height"]
    return entry


def efhub_all():
    return {r["card_id"]: _efhub_entry(r) for r in _rows("SELECT * FROM efhub_card")}


def efhub_put(card_id, entry):
    rating = entry.get("rating")
    if rating is not None and _rating_text(float(rating)) != rating:
        raise ValueError(f"efhub card {card_id}: rating {rating!r} is not a two-decimal string")
    base = {k: v for k, v in entry.items() if k not in IDENTITY}
    values = {"card_id": str(card_id), **_encode(base, EFHUB, f"efhub card {card_id}")}
    values["has_identity"] = int(any(k in entry for k in IDENTITY))
    values["age"], values["height"] = entry.get("age"), entry.get("height")
    with _write() as conn:
        _insert(conn, "efhub_card", values)


STANDARD_TM = {k: (k, _same, _same) for k in ("nation", "name", "pos", "status", "tm_id", "how", "note", "t")}
STANDARD_TM.update({"club_ok": ("club_ok", _flag, bool), "club_rejected": ("club_rejected", _flag, bool),
                    "numbers": ("numbers", _dump, json.loads)})


def standard_tm_get(card_id):
    r = _row("SELECT * FROM standard_tm WHERE card_id = ?", (str(card_id),))
    return None if r is None else _decode(r, STANDARD_TM)


def standard_tm_all():
    return {r["card_id"]: _decode(r, STANDARD_TM) for r in _rows("SELECT * FROM standard_tm ORDER BY card_id")}


def standard_tm_put(card_id, entry):
    values = {"card_id": str(card_id), **_encode(entry, STANDARD_TM, f"standard_tm card {card_id}")}
    with _write() as conn:
        _insert(conn, "standard_tm", values)


def standard_tm_delete(card_ids):
    with _write() as conn:
        conn.executemany("DELETE FROM standard_tm WHERE card_id = ?", [(str(c),) for c in card_ids])


TM_CLUB = {k: (k, _same, _same) for k in ("club", "t", "name", "full_name", "age", "height", "loan_from",
                                          "history_t")}
TM_CLUB["profile"] = ("profile", _flag, bool)
TM_HISTORY = {"club": ("club", _same, _same), "club_id": ("club_id", _same, _same),
              "left": ("left_on", _same, _same), "type": ("type", _same, _same)}


def _tm_club_entry(r, history):
    entry = _decode(r, TM_CLUB)
    if r["history_t"] is not None:
        entry["history"] = history
    return entry


def tm_club_get(tm_id):
    r = _row("SELECT * FROM tm_club WHERE tm_id = ?", (str(tm_id),))
    if r is None:
        return None
    history = [_decode(h, TM_HISTORY)
               for h in _rows("SELECT * FROM tm_club_history WHERE tm_id = ? ORDER BY idx", (str(tm_id),))]
    return _tm_club_entry(r, history)


def tm_club_all():
    history = {}
    for h in _rows("SELECT * FROM tm_club_history ORDER BY tm_id, idx"):
        history.setdefault(h["tm_id"], []).append(_decode(h, TM_HISTORY))
    return {r["tm_id"]: _tm_club_entry(r, history.get(r["tm_id"], []))
            for r in _rows("SELECT * FROM tm_club ORDER BY tm_id")}


def tm_club_put(tm_id, entry):
    history = entry.get("history")
    if (history is None) != (entry.get("history_t") is None):
        raise ValueError(f"tm_club {tm_id}: history and history_t must be saved together")
    base = {k: v for k, v in entry.items() if k != "history"}
    values = {"tm_id": str(tm_id), **_encode(base, TM_CLUB, f"tm_club {tm_id}")}
    with _write() as conn:
        _insert(conn, "tm_club", values)
        conn.execute("DELETE FROM tm_club_history WHERE tm_id = ?", (str(tm_id),))
        for idx, h in enumerate(history or []):
            _insert(conn, "tm_club_history",
                    {"tm_id": str(tm_id), "idx": idx, **_encode(h, TM_HISTORY, f"tm_club {tm_id} history")})


def _search_entry(r):
    reserve = {"id": r["reserve_id"], "name": r["reserve_name"]} if r["reserve_id"] is not None else None
    return {"id": r["club_id"], "name": r["name"], "reserve": reserve, "t": r["t"]}


def tm_club_search_get(key):
    r = _row("SELECT * FROM tm_club_search WHERE search_key = ?", (key,))
    return None if r is None else _search_entry(r)


def tm_club_search_all():
    return {r["search_key"]: _search_entry(r) for r in _rows("SELECT * FROM tm_club_search ORDER BY search_key")}


def tm_club_search_put(key, found):
    unknown = set(found) - {"id", "name", "reserve", "t"}
    if unknown:
        raise KeyError(f"tm_club_search {key}: no column for {sorted(unknown)}")
    reserve = found.get("reserve") or {}
    with _write() as conn:
        _insert(conn, "tm_club_search", {"search_key": key, "club_id": found["id"], "name": found["name"],
                                         "reserve_id": reserve.get("id"), "reserve_name": reserve.get("name"),
                                         "t": found["t"]})


SQUAD_PLAYER = {"pid": ("tm_id", _same, _same), "name": ("name", _same, _same), "born": ("born", _same, _same),
                "age": ("age", _same, _same), "height": ("height", _same, _same), "pos": ("pos", _same, _same),
                "nations": ("nations", _dump, json.loads)}


def _squad_entry(r, players):
    return {"name": r["name"], "players": players, "t": r["t"]}


def tm_squad_get(club_id):
    r = _row("SELECT * FROM tm_squad WHERE club_id = ?", (str(club_id),))
    if r is None:
        return None
    players = [_decode(p, SQUAD_PLAYER)
               for p in _rows("SELECT * FROM tm_squad_player WHERE club_id = ? ORDER BY idx", (str(club_id),))]
    return _squad_entry(r, players)


def tm_squad_all():
    players = {}
    for p in _rows("SELECT * FROM tm_squad_player ORDER BY club_id, idx"):
        players.setdefault(p["club_id"], []).append(_decode(p, SQUAD_PLAYER))
    return {r["club_id"]: _squad_entry(r, players.get(r["club_id"], []))
            for r in _rows("SELECT * FROM tm_squad ORDER BY club_id")}


def tm_squad_put(club_id, entry):
    unknown = set(entry) - {"name", "players", "t"}
    if unknown:
        raise KeyError(f"tm_squad {club_id}: no column for {sorted(unknown)}")
    with _write() as conn:
        _insert(conn, "tm_squad", {"club_id": str(club_id), "name": entry["name"], "t": entry["t"]})
        conn.execute("DELETE FROM tm_squad_player WHERE club_id = ?", (str(club_id),))
        for idx, p in enumerate(entry["players"]):
            _insert(conn, "tm_squad_player",
                    {"club_id": str(club_id), "idx": idx, **_encode(p, SQUAD_PLAYER, f"tm_squad {club_id} player")})


ALIAS_VOTE = {"tm": ("tm_id", _same, _same), "cards": ("cards", _dump, json.loads),
              "clubs": ("clubs", _dump, json.loads), "by": ("basis", _same, _same)}


_alias = None


def _data_version():
    return _row("PRAGMA data_version")[0]


def _alias_copy(data):
    return {k: [dict(p, cards=list(p["cards"]), clubs=list(p["clubs"])) for p in v] for k, v in data.items()}


def alias_candidates_all():
    global _alias
    with _lock:
        version = _data_version()
        if _alias is None or _alias[0] != version:
            data = {}
            for r in _rows("SELECT * FROM club_alias_candidate ORDER BY rowid"):
                data.setdefault(r["card_club"], []).append(_decode(r, ALIAS_VOTE))
            _alias = (version, data)
        return _alias_copy(_alias[1])


def alias_candidates_replace(data):
    global _alias
    with _lock:
        with _write() as conn:
            conn.execute("DELETE FROM club_alias_candidate")
            for card_club, players in data.items():
                for idx, p in enumerate(players):
                    _insert(conn, "club_alias_candidate",
                            {"card_club": card_club, "idx": idx,
                             **_encode(p, ALIAS_VOTE, f"club_alias_candidate {card_club}")})
        _alias = None


def pending_all():
    data = {}
    for r in _rows("SELECT * FROM standard_pending ORDER BY country, idx"):
        data.setdefault(r["country"], {"t": r["t"], "targets": []})["targets"].append(json.loads(r["target"]))
    return data


def pending_replace(data):
    with _write() as conn:
        conn.execute("DELETE FROM standard_pending")
        for country, entry in data.items():
            unknown = set(entry) - {"t", "targets"}
            if unknown:
                raise KeyError(f"standard_pending {country}: no column for {sorted(unknown)}")
            for idx, target in enumerate(entry.get("targets") or []):
                _insert(conn, "standard_pending",
                        {"country": country, "idx": idx, "t": entry["t"],
                         "target": json.dumps(target, ensure_ascii=False, sort_keys=True)})
