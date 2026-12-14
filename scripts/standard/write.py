import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
from datetime import date

import cardfetch
import efhub
import fetch_game_data
import sort_players
from common import runlock
from common.paths import DB_PATH, ROOT
from efootball_build import card_key, norm as _norm
from fetch_game_data import load_player_id_map, parse_line, resolve_players_file, resolve_row_id
from jersey_fetch.players_file import country_display_name
from jersey_fetch.storage import init_db, seed_jersey
from standard.cards import split_csv
from standard.data import CARD_CACHE_PATH, CARD_NAMES_PATH, save_pending, set_player_name


RERATED = ("rating", "relink", "link")


class WriteFailed(Exception):
    pass


def read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def atomic_bytes(path, data, sort=False):
    path = str(path)
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if sort:
            sort_players.sort_file(tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _restore(path, data):
    if data is None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    else:
        atomic_bytes(path, data)


def json_bytes(data, newline):
    return (json.dumps(data, ensure_ascii=False, indent=1) + ("\n" if newline else "")).encode("utf-8")


def row_text(p):
    return (f"{p['tm_name']}, {p['pos']}, {p['rating']:.2f}, {p['recent']}, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}")


def _set_rating(line, rating):
    parts = line.split(",")
    lead = parts[2][: len(parts[2]) - len(parts[2].lstrip())]
    parts[2] = f"{lead}{rating:.2f}"
    return ",".join(parts)


def _set_position(line, pos):
    parts = line.split(",")
    lead = parts[1][: len(parts[1]) - len(parts[1].lstrip())]
    parts[1] = f"{lead}{pos}"
    return ",".join(parts)


def _set_positions(line, prof, semi):
    spans = [m.span() for m in re.finditer(r"\[[^\]]*\]", line)]
    if len(spans) != 2:
        raise WriteFailed(f"expected two bracketed position lists: {line.strip()}")
    (a, b), (c, d) = spans
    fmt = efhub.format_positions
    return line[:a] + fmt(prof) + line[b:c] + fmt(semi) + line[d:]


def players_content(path, plan, added):
    by_line = {a["line"]: a for a in plan}
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    out, counts = [], {"removed": 0, "updated": 0, "relinked": 0, "positions": 0, "renamed": 0, "moved": 0}
    for n, line in enumerate(lines, start=1):
        a = by_line.get(n)
        if a and (a["action"] in RERATED + ("remove",) or a.get("new_prof") is not None or a.get("rename")):
            ok, data = parse_line(line.strip(), n)
            if not ok or data["card_type"] != "Standard" or data["name"] != a["name"] \
                    or data["position"] != a["pos"]:
                raise WriteFailed(f"line {n} changed since it was planned: {line.strip()}")
            if a["action"] == "remove":
                counts["removed"] += 1
                continue
            if a.get("new_rating") is not None and round(data["rating"], 2) != a["new_rating"]:
                line = _set_rating(line, a["new_rating"])
                counts["updated"] += 1
            if a.get("new_prof") is not None and (
                    set(split_csv(data["proficient_positions"])) != set(a["new_prof"])
                    or set(split_csv(data["semiproficient_positions"])) != set(a["new_semi"])):
                line = _set_positions(line, a["new_prof"], a["new_semi"])
                counts["positions"] += 1
            if a["action"] == "relink":
                counts["relinked"] += 1
            if a.get("new_pos") and a["new_pos"] != data["position"]:
                line = _set_position(line, a["new_pos"])
                counts["moved"] += 1
            if a.get("rename"):
                lead = line[: len(line) - len(line.lstrip())]
                line = lead + a["rename"]["to"] + line.lstrip()[len(a["name"]):]
                counts["renamed"] += 1
        out.append(line)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    out += [row_text(p) + "\n" for p in added]
    return "".join(out), counts


def check_added(country, added):
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        name_map, ambiguous = load_player_id_map(conn)
        ok, skipped = [], []
        for p in added:
            data = {"name": p["tm_name"], "position": p["pos"]}
            try:
                pid = resolve_row_id(conn, country, data, name_map, ambiguous, 0)
            except ValueError as exc:
                skipped.append((p, str(exc)))
                continue
            if str(pid) != str(p["tm_id"]):
                skipped.append((p, f"'{p['tm_name']}' resolves to player_id {pid}, not Transfermarkt id "
                                   f"{p['tm_id']}; add an alias or override"))
                continue
            ok.append(p)
    finally:
        conn.close()
    return ok, skipped


def needs_alias(file_name, pesdb_name):
    return cardfetch.name_score(file_name, pesdb_name) == 0 and cardfetch.loose_score(file_name, pesdb_name) != 3


def update_card_names(country, added, raw, plan=()):
    data = json.loads(raw) if raw else {}
    nation = data.setdefault(country, {})
    known = {_norm(k): k for k in nation}
    added_names, notes = [], []
    for a in plan:
        r = a.get("rename")
        if not r:
            continue
        old = known.get(_norm(a["name"]))
        if old and _norm(nation[old]) == _norm(r["card_name"]):
            del nation[old]
            del known[_norm(a["name"])]
            added_names.append(f"removed {old} -> {r['card_name']}")
        added = list(added) + [{"tm_name": r["to"], "card_name": r["card_name"], "name": r["card_name"]}]
    for p in added:
        pesdb_name = p.get("card_name") or p["name"]
        if not needs_alias(p["tm_name"], pesdb_name):
            continue
        k = known.get(_norm(p["tm_name"]))
        if k is None:
            nation[p["tm_name"]] = pesdb_name
            known[_norm(p["tm_name"])] = p["tm_name"]
            added_names.append(f"{p['tm_name']} -> {pesdb_name}")
        elif _norm(nation[k]) != _norm(pesdb_name):
            notes.append(f"card_names.json already maps {k} -> {nation[k]}, not {pesdb_name}; left as is")
    if not nation:
        del data[country]
    return data, added_names, notes


def update_card_cache(country, plan, added, raw, today):
    data = json.loads(raw) if raw else {}
    cards, miss = data.get("cards", {}), data.get("miss", {})
    stats = {"seeded": 0, "kept": 0, "rekeyed": 0, "rerated": 0, "dropped": 0}
    seeded = []

    def seed(key, card_id, ctype, ovr, mx, rating):
        rated = f"{rating:.2f}"
        miss.pop(key, None)
        old = cards.get(key)
        if old and str(old.get("id")) == str(card_id) and old.get("rating") == rated \
                and old.get("status") == "confirmed":
            stats["kept"] += 1
            seeded.append((key, old, "already seeded"))
            return
        cards[key] = {"id": str(card_id), "type": ctype, "ovr": ovr, "max": mx, "rating": rated,
                      "status": "confirmed", "t": today}
        stats["seeded"] += 1
        seeded.append((key, cards[key], "seeded"))

    for a in plan:
        old_key = card_key(country, a["name"], a["pos"], "Standard", a["rating"])
        if a["action"] == "remove":
            hit = cards.pop(old_key, None)
            gone = miss.pop(old_key, None)
            stats["dropped"] += int(hit is not None or gone is not None)
            continue
        if a.get("rename") and a.get("new_rating") is None:
            a = {**a, "new_rating": a["rating"]}
        if (a["action"] not in RERATED and not a.get("rename")) or a.get("new_rating") is None:
            continue
        name = a["rename"]["to"] if a.get("rename") else a["name"]
        new_key = card_key(country, name, a.get("new_pos") or a["pos"], "Standard", a["new_rating"])
        if new_key != old_key:
            moved = cards.pop(old_key, None)
            miss.pop(old_key, None)
            if moved is not None:
                cards[new_key] = moved
                stats["rekeyed"] += 1
        if a["action"] == "relink" or a.get("seed") or a.get("rename"):
            seed(new_key, a["new_id"], a.get("type", "Standard"), a["ovr"], a.get("max", a["ovr"]),
                 a["new_rating"])
            continue
        entry = cards.get(new_key)
        rated = f"{a['new_rating']:.2f}"
        if entry is not None and entry.get("rating") != rated:
            entry["rating"] = rated
            entry["ovr"], entry["max"] = a["ovr"], a.get("max", entry.get("max"))
            stats["rerated"] += 1
    for p in added:
        seed(card_key(country, p["tm_name"], p["pos"], "Standard", p["rating"]), p["card_id"],
             p.get("type", "Standard"), p["ovr"], p.get("max", p["ovr"]), p["rating"])
    out = {"cards": dict(sorted(cards.items())), "miss": dict(sorted(miss.items()))}
    return out, stats, seeded


def seed_numbers(country, added, out=print):
    seeded = [p for p in added if p.get("seed")]
    if not seeded:
        return
    conn = init_db()
    try:
        for p in seeded:
            if seed_jersey(conn, p["tm_id"], p["seed"], country_display_name(country), p["tm_name"]):
                out(f"  {'seed':<10} {p['tm_name']} #{p['seed']['number']}")
    finally:
        conn.close()


def reload_nation(country):
    old_argv = sys.argv[:]
    try:
        sys.argv[:] = [str(ROOT / "scripts" / "fetch_game_data.py"), country]
        fetch_game_data.main()
    finally:
        sys.argv[:] = old_argv


def write_changes(country, plan, planned, pending_before, out=print, verbose=False):
    with runlock.section(f"write_changes {country}"):
        return _write_changes(country, plan, planned, pending_before, out, verbose)


def _write_changes(country, plan, planned, pending_before, out=print, verbose=False):
    players_path = resolve_players_file(country)
    for p in planned:
        if p.get("db_name"):
            set_player_name(p["tm_id"], p["db_name"])
    added, skipped = check_added(country, planned)
    for p, why in skipped:
        out(f"  {'write':<10} - skipped {row_text(p)} (card #{p['card_id']}): {why}")
    changes = [a for a in plan if a["action"] == "remove" or a.get("new_prof") is not None or a.get("rename")
               or (a["action"] in RERATED and a.get("new_rating") is not None
                   and (a["new_rating"] != a["rating"] or a["action"] == "relink" or a.get("seed")))]
    if not changes and not added:
        out(f"  {'write':<10} nothing to write")
        return 0
    originals = {path: read_bytes(path) for path in (players_path, CARD_CACHE_PATH, CARD_NAMES_PATH)}
    content, counts = players_content(players_path, plan, added)
    cache, stats, seeded = update_card_cache(country, plan, added, originals[CARD_CACHE_PATH],
                                             date.today().isoformat())
    names, alias_added, notes = update_card_names(country, added, originals[CARD_NAMES_PATH], plan)
    for note in notes:
        out(f"  {'names':<10} {note}")
    names_newline = originals[CARD_NAMES_PATH] is None or originals[CARD_NAMES_PATH].endswith(b"\n")
    cache_newline = bool(originals[CARD_CACHE_PATH]) and originals[CARD_CACHE_PATH].endswith(b"\n")
    try:
        atomic_bytes(players_path, content.encode("utf-8"), sort=True)
        atomic_bytes(CARD_CACHE_PATH, json_bytes(cache, cache_newline))
        if alias_added:
            atomic_bytes(CARD_NAMES_PATH, json_bytes(names, names_newline))
        reload_nation(country)
        seed_numbers(country, added, out)
    except BaseException as exc:
        for path, data in originals.items():
            _restore(path, data)
        save_pending(pending_before)
        reason = f"exit {exc.code}" if isinstance(exc, SystemExit) else f"{type(exc).__name__}: {exc}"
        out(f"  {'write':<10} ! failed ({reason}); restored {os.path.basename(players_path)}, "
            f"{CARD_CACHE_PATH.name}, {CARD_NAMES_PATH.name} and standard_pending")
        return 1
    if verbose:
        for key, entry, how in seeded:
            out(f"  {'cache':<10} {how} {key} #{entry['id']} {entry['rating']}")
    for a in alias_added:
        out(f"  {'names':<10} added {a}")
    out(f"  {'write':<10} {os.path.basename(players_path)}: +{len(added)} added, -{counts['removed']} removed, "
        f"{counts['updated']} rating(s) updated, {counts['positions']} position list(s) updated, "
        f"{counts['relinked']} relinked, {counts['moved']} position(s) moved, {counts['renamed']} renamed")
    out(f"  {'':<10} {CARD_CACHE_PATH.name}: {stats['seeded']} seeded, {stats['kept']} already seeded, "
        f"{stats['rekeyed']} re-keyed, {stats['rerated']} rating field(s) updated, {stats['dropped']} dropped; "
        f"{CARD_NAMES_PATH.name}: {len(alias_added)} added")
    return 0
