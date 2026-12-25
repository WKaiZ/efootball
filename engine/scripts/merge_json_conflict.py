import json
import subprocess
import sys
from pathlib import Path


CACHE_DEPTH = {
    "engine/data/card_cache.json": 2,
    "engine/data/img_cache.json": 2,
    "engine/data/tm_img_cache.json": 2,
}
MISSING = object()


def load_stage(path, stage):
    result = subprocess.run(["git", "show", f":{stage}:{path}"], capture_output=True)
    return json.loads(result.stdout) if result.returncode == 0 else MISSING


def merge(base, upstream, local, depth, key=""):
    if local == base or upstream == local:
        return upstream
    if upstream == base:
        return local
    if depth and isinstance(upstream, dict) and isinstance(local, dict):
        if base is MISSING:
            base = {}
        if isinstance(base, dict):
            merged = {}
            for name in sorted(base.keys() | upstream.keys() | local.keys()):
                value = merge(base.get(name, MISSING), upstream.get(name, MISSING),
                              local.get(name, MISSING), depth - 1, f"{key}/{name}")
                if value is not MISSING:
                    merged[name] = value
            return merged
    raise ValueError(f"Conflicting edits to cache record {key or '/'}")


def main(path):
    if path not in CACHE_DEPTH:
        raise ValueError(f"No automatic merge defined for {path}")
    base, upstream, local = (load_stage(path, i) for i in (1, 2, 3))
    merged = merge(base, upstream, local, CACHE_DEPTH[path])
    if merged is MISSING:
        Path(path).unlink(missing_ok=True)
    else:
        Path(path).write_text(json.dumps(merged, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
