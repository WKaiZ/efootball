import os

from common.files import read_json, write_json

KEYS = ("transfermarkt", "tm_null", "tm_err")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SHARED_PATH = os.path.join(ROOT, "data", "tm_img_cache.json")

def load():
    data = read_json(SHARED_PATH, {})
    for k in KEYS:
        data.setdefault(k, {})
    return data

def merge_legacy(shared, local):
    for k in KEYS:
        for tid, v in (local.get(k) or {}).items():
            if k == "transfermarkt":
                shared[k].setdefault(tid, v)
            else:
                shared[k][tid] = max(shared[k].get(tid, 0), v)
        local[k] = shared[k]
    return shared

def save(shared):
    os.makedirs(os.path.dirname(SHARED_PATH), exist_ok=True)
    out = {k: shared[k] for k in KEYS}
    write_json(SHARED_PATH, out)
