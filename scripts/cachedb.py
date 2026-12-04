import atexit
import copy
import fcntl
import json
import os
import sqlite3
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(os.environ.get("EFOOTBALL_CACHE_DIR") or ROOT / "cache")
DB_PATH = ROOT / "pes.db"

_lock = threading.RLock()
_stores = {}
_UMASK = os.umask(0)
os.umask(_UMASK)


_GONE = object()


@contextmanager
def _file_lock():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(CACHE_DIR / ".lock", os.O_RDWR | os.O_CREAT, 0o666 & ~_UMASK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class Store:
    def __init__(self, name):
        self.name = name
        self.path = CACHE_DIR / f"{name}.jsonl"
        self.data = None
        self.dirty = False
        self.version = 0
        self.ops = {}

    def _read(self):
        data, lines, ordered, prev = {}, 0, True, None
        try:
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        key = rec["k"]
                    except (ValueError, KeyError, TypeError):
                        ordered = False
                        continue
                    lines += 1
                    if prev is not None and key <= prev:
                        ordered = False
                    prev = key
                    if "v" in rec:
                        data[key] = rec["v"]
                    else:
                        data.pop(key, None)
        except FileNotFoundError:
            pass
        return data, ordered and lines == len(data)

    def load(self):
        if self.data is not None:
            return self.data
        self.data, clean = self._read()
        self.dirty = not clean
        return self.data

    def _append(self, records):
        with _file_lock():
            with open(self.path, "a", encoding="utf-8") as fh:
                for rec in records:
                    fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        self.dirty = True
        self.version += 1

    def put(self, key, value):
        self.load()[key] = value
        self.ops[key] = value
        self._append([{"k": key, "v": value}])

    def delete(self, keys):
        data = self.load()
        gone = [k for k in keys if k in data]
        for k in gone:
            del data[k]
            self.ops[k] = _GONE
        if gone:
            self._append([{"k": k} for k in gone])

    def replace(self, data):
        current = self.load()
        for k in current:
            if k not in data:
                self.ops[k] = _GONE
        for k, v in data.items():
            if k not in current or current[k] != v:
                self.ops[k] = v
        self.data = dict(data)
        self.version += 1
        self.compact(force=True)

    def compact(self, force=False):
        if self.data is None or not (self.dirty or force):
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with _file_lock():
            data, _clean = self._read()
            for k, v in self.ops.items():
                if v is _GONE:
                    data.pop(k, None)
                else:
                    data[k] = v
            fd, tmp = tempfile.mkstemp(dir=CACHE_DIR, prefix=f".{self.name}.", suffix=".tmp")
            try:
                os.chmod(tmp, 0o666 & ~_UMASK)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    for key in sorted(data):
                        fh.write(json.dumps({"k": key, "v": data[key]}, ensure_ascii=False, sort_keys=True) + "\n")
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        self.data = data
        self.ops = {}
        self.dirty = False
        self.version += 1


def store(name):
    with _lock:
        s = _stores.get(name)
        if s is None:
            s = _stores[name] = Store(name)
        return s


def flush():
    with _lock:
        for s in _stores.values():
            s.compact()


atexit.register(flush)


def _get(ns, key):
    with _lock:
        value = store(ns).load().get(str(key))
        return None if value is None else copy.deepcopy(value)


def _put(ns, key, value):
    with _lock:
        store(ns).put(str(key), copy.deepcopy(value))


def _all(ns):
    with _lock:
        return copy.deepcopy(store(ns).load())


def get(ns, key):
    return _get(ns, key)


def put(ns, key, value):
    _put(ns, key, value)


def delete(ns, keys):
    with _lock:
        store(ns).delete([str(k) for k in keys])


def all_entries(ns):
    return _all(ns)


PESDB_LIST_KEYS = ("pages", "truncated", "fetched_at", "nation_id", "gv")
PESDB_CARD_KEYS = ("id", "name", "type", "pos", "ovr", "max")


def _list_copy(entry):
    return {**entry, "cards": list(entry.get("cards") or [])}


def pesdb_list_get(key):
    with _lock:
        hit = store("pesdb_list").load().get(key)
        return None if hit is None else _list_copy(hit)


def pesdb_lists(prefix=""):
    with _lock:
        data = store("pesdb_list").load()
        return {k: _list_copy(v) for k, v in sorted(data.items()) if k.startswith(prefix)}


def pesdb_list_stamp():
    with _lock:
        s = store("pesdb_list")
        return len(s.load()), s.version


def pesdb_list_put(key, entry):
    unknown = set(entry) - set(PESDB_LIST_KEYS) - {"cards"}
    if unknown:
        raise KeyError(f"pesdb list {key}: no field for {sorted(unknown)}")
    cards = []
    for c in entry.get("cards") or []:
        extra = set(c) - set(PESDB_CARD_KEYS)
        if extra:
            raise KeyError(f"pesdb list {key} card: no field for {sorted(extra)}")
        cards.append({k: c[k] for k in PESDB_CARD_KEYS if k in c})
    value = {k: entry[k] for k in PESDB_LIST_KEYS if k in entry}
    value["truncated"] = bool(value.get("truncated"))
    value["cards"] = cards
    with _lock:
        store("pesdb_list").put(key, value)


EFHUB_KEYS = ("rating", "ovr", "t", "prof", "semi", "club", "pesdb_pos", "pesdb_ovr", "age", "height",
              "weight", "foot", "wf_usage", "wf_acc", "gp", "cap", "gv")


def _rating_text(value):
    return f"{value:.2f}"


def efhub_all():
    return _all("efhub")


def efhub_put(card_id, entry):
    rating = entry.get("rating")
    if rating is not None and _rating_text(float(rating)) != rating:
        raise ValueError(f"efhub card {card_id}: rating {rating!r} is not a two-decimal string")
    unknown = set(entry) - set(EFHUB_KEYS)
    if unknown:
        raise KeyError(f"efhub card {card_id}: no field for {sorted(unknown)}")
    player = ("age", "height", "weight", "foot", "wf_usage", "wf_acc", "gp", "cap")
    _put("efhub", str(card_id), {k: v for k, v in entry.items() if v is not None or k in player})


STANDARD_TM_KEYS = ("nation", "name", "pos", "status", "tm_id", "how", "note", "t", "club_ok", "club_rejected",
                    "numbers")


def standard_tm_get(card_id):
    return _get("standard_tm", card_id)


def standard_tm_all():
    return _all("standard_tm")


def standard_tm_put(card_id, entry):
    unknown = set(entry) - set(STANDARD_TM_KEYS)
    if unknown:
        raise KeyError(f"standard_tm card {card_id}: no field for {sorted(unknown)}")
    _put("standard_tm", card_id, {k: v for k, v in entry.items() if v is not None})


def standard_tm_delete(card_ids):
    delete("standard_tm", card_ids)


TM_CLUB_KEYS = ("club", "t", "name", "full_name", "age", "height", "loan_from", "history_t", "profile", "history",
                "born", "foot")


def tm_club_get(tm_id):
    return _get("tm_club", tm_id)


def tm_club_all():
    return _all("tm_club")


def tm_club_put(tm_id, entry):
    if (entry.get("history") is None) != (entry.get("history_t") is None):
        raise ValueError(f"tm_club {tm_id}: history and history_t must be saved together")
    unknown = set(entry) - set(TM_CLUB_KEYS)
    if unknown:
        raise KeyError(f"tm_club {tm_id}: no field for {sorted(unknown)}")
    _put("tm_club", tm_id, {k: v for k, v in entry.items() if v is not None})


def tm_club_search_get(key):
    return _get("tm_club_search", key)


def tm_club_search_all():
    return _all("tm_club_search")


def tm_club_search_put(key, found):
    unknown = set(found) - {"id", "name", "country", "reserve", "t"}
    if unknown:
        raise KeyError(f"tm_club_search {key}: no field for {sorted(unknown)}")
    _put("tm_club_search", key, {"id": found["id"], "name": found["name"], "country": found.get("country") or "",
                                 "reserve": found.get("reserve"), "t": found["t"]})


def tm_squad_get(club_id):
    return _get("tm_squad", club_id)


def tm_squad_all():
    return _all("tm_squad")


def tm_squad_put(club_id, entry):
    unknown = set(entry) - {"name", "players", "t"}
    if unknown:
        raise KeyError(f"tm_squad {club_id}: no field for {sorted(unknown)}")
    _put("tm_squad", club_id, entry)


def alias_candidates_all():
    return _all("club_alias_candidate")


def alias_candidates_replace(data):
    with _lock:
        store("club_alias_candidate").replace(copy.deepcopy(data))


def pending_all():
    return _all("standard_pending")


def pending_replace(data):
    for country, entry in data.items():
        unknown = set(entry) - {"t", "targets"}
        if unknown:
            raise KeyError(f"standard_pending {country}: no field for {sorted(unknown)}")
    with _lock:
        store("standard_pending").replace(copy.deepcopy(data))


LEGACY_TABLES = ("pesdb_list", "pesdb_list_card", "efhub_card", "standard_tm", "tm_club", "tm_club_history",
                 "tm_club_search", "tm_squad", "tm_squad_player", "club_alias_candidate", "standard_pending")


def _split(text):
    return None if text is None else [p for p in text.split(",") if p]


def migrate(db_path=DB_PATH, drop=True, out=print):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        legacy = [t for t in LEGACY_TABLES if t in have]
        if not legacy:
            out(f"  {'cache':<10} pes.db has no cache tables; nothing to migrate")
            return 0
        rows = lambda sql: conn.execute(sql).fetchall()
        moved = {}

        def keep(ns, key, value):
            s = store(ns)
            if key not in s.load():
                s.load()[key] = value
                s.dirty = True
                moved[ns] = moved.get(ns, 0) + 1

        if "pesdb_list" in have:
            cards = {}
            for r in rows("SELECT * FROM pesdb_list_card ORDER BY list_key, idx"):
                cards.setdefault(r["list_key"], []).append(
                    {"id": r["card_id"], "name": r["name"], "type": r["type"], "pos": r["pos"], "ovr": r["ovr"],
                     "max": r["max"]})
            for r in rows("SELECT * FROM pesdb_list"):
                keep("pesdb_list", r["list_key"], {"pages": r["pages"], "truncated": bool(r["truncated"]),
                                                   "fetched_at": r["fetched_at"], "nation_id": r["nation_id"],
                                                   "cards": cards.get(r["list_key"], [])})
        if "efhub_card" in have:
            for r in rows("SELECT * FROM efhub_card"):
                e = {"rating": _rating_text(r["rating"]), "ovr": r["ovr"], "t": r["t"], "prof": _split(r["prof"]),
                     "semi": _split(r["semi"]), "club": r["club"], "pesdb_pos": r["pesdb_pos"],
                     "pesdb_ovr": r["pesdb_ovr"]}
                e = {k: v for k, v in e.items() if v is not None}
                if r["has_identity"]:
                    e["age"], e["height"] = r["age"], r["height"]
                keep("efhub", r["card_id"], e)
        if "standard_tm" in have:
            for r in rows("SELECT * FROM standard_tm"):
                e = {k: r[k] for k in ("nation", "name", "pos", "status", "tm_id", "how", "note", "t")}
                e["club_ok"] = None if r["club_ok"] is None else bool(r["club_ok"])
                e["club_rejected"] = None if r["club_rejected"] is None else bool(r["club_rejected"])
                e["numbers"] = None if r["numbers"] is None else json.loads(r["numbers"])
                keep("standard_tm", r["card_id"], {k: v for k, v in e.items() if v is not None})
        if "tm_club" in have:
            history = {}
            for h in rows("SELECT * FROM tm_club_history ORDER BY tm_id, idx"):
                history.setdefault(h["tm_id"], []).append(
                    {"club": h["club"], "club_id": h["club_id"], "left": h["left_on"], "type": h["type"]})
            for r in rows("SELECT * FROM tm_club"):
                e = {k: r[k] for k in ("club", "t", "name", "full_name", "age", "height", "loan_from", "history_t")}
                e["profile"] = None if r["profile"] is None else bool(r["profile"])
                if r["history_t"] is not None:
                    e["history"] = history.get(r["tm_id"], [])
                keep("tm_club", r["tm_id"], {k: v for k, v in e.items() if v is not None})
        if "tm_club_search" in have:
            for r in rows("SELECT * FROM tm_club_search"):
                reserve = {"id": r["reserve_id"], "name": r["reserve_name"]} if r["reserve_id"] is not None else None
                keep("tm_club_search", r["search_key"], {"id": r["club_id"], "name": r["name"], "reserve": reserve,
                                                         "t": r["t"]})
        if "tm_squad" in have:
            players = {}
            for p in rows("SELECT * FROM tm_squad_player ORDER BY club_id, idx"):
                e = {"pid": p["tm_id"], "name": p["name"], "born": p["born"], "age": p["age"],
                     "height": p["height"], "pos": p["pos"], "nations": json.loads(p["nations"])}
                players.setdefault(p["club_id"], []).append({k: v for k, v in e.items() if v is not None})
            for r in rows("SELECT * FROM tm_squad"):
                keep("tm_squad", r["club_id"], {"name": r["name"], "players": players.get(r["club_id"], []),
                                                "t": r["t"]})
        if "club_alias_candidate" in have:
            for r in rows("SELECT * FROM club_alias_candidate ORDER BY rowid"):
                s = store("club_alias_candidate")
                vote = {"tm": r["tm_id"], "cards": json.loads(r["cards"]), "clubs": json.loads(r["clubs"])}
                if r["basis"] is not None:
                    vote["by"] = r["basis"]
                s.load().setdefault(r["card_club"], []).append(vote)
                s.dirty = True
                moved["club_alias_candidate"] = moved.get("club_alias_candidate", 0) + 1
        if "standard_pending" in have:
            s = store("standard_pending")
            for r in rows("SELECT * FROM standard_pending ORDER BY country, idx"):
                if r["country"] in s.load() and not s.load()[r["country"]].get("_migrating"):
                    continue
                entry = s.load().setdefault(r["country"], {"t": r["t"], "targets": [], "_migrating": True})
                entry["targets"].append(json.loads(r["target"]))
                s.dirty = True
                moved["standard_pending"] = moved.get("standard_pending", 0) + 1
            for entry in s.load().values():
                entry.pop("_migrating", None)
        flush()
        out(f"  {'cache':<10} moved into {CACHE_DIR.name}/: " +
            (", ".join(f"{n} {ns}" for ns, n in sorted(moved.items())) or "nothing new"))
        if drop:
            with conn:
                for t in legacy:
                    conn.execute(f"DROP TABLE IF EXISTS {t}")
            conn.execute("VACUUM")
            out(f"  {'cache':<10} dropped {len(legacy)} cache table(s) from {Path(db_path).name}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    if sys.argv[1:] in (["--migrate"], ["--migrate", "--keep"]):
        sys.exit(migrate(drop="--keep" not in sys.argv))
    print("usage: cachedb.py --migrate [--keep]   (move pes.db cache tables into cache/; --keep leaves pes.db as is)")
    sys.exit(2)
