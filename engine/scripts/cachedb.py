import atexit
import copy
import fcntl
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(os.environ.get("EFOOTBALL_CACHE_DIR") or ROOT / "cache")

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
        self._append([{"k": key, "v": value}])

    def delete(self, keys):
        data = self.load()
        gone = [k for k in keys if k in data]
        for k in gone:
            del data[k]
        if gone:
            self._append([{"k": k} for k in gone])

    def replace(self, data):
        current = self.load()
        changes = {k: _GONE for k in current if k not in data}
        changes.update({k: v for k, v in data.items() if k not in current or current[k] != v})
        self.compact(changes)

    def compact(self, changes=None):
        if self.data is None or not (self.dirty or changes):
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with _file_lock():
            data, _clean = self._read()
            for k, v in (changes or {}).items():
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
              "weight", "foot", "wf_usage", "wf_acc", "gp", "cap", "gv", "rating_rev")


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
                "born", "foot", "pos")


def tm_club_get(tm_id):
    return _get("tm_club", tm_id)


def tm_club_put(tm_id, entry):
    if (entry.get("history") is None) != (entry.get("history_t") is None):
        raise ValueError(f"tm_club {tm_id}: history and history_t must be saved together")
    unknown = set(entry) - set(TM_CLUB_KEYS)
    if unknown:
        raise KeyError(f"tm_club {tm_id}: no field for {sorted(unknown)}")
    _put("tm_club", tm_id, {k: v for k, v in entry.items() if v is not None})


def tm_club_search_get(key):
    return _get("tm_club_search", key)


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
