import argparse
import asyncio
import json
import math
import os
import sqlite3
import stat
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import cardfetch
import efhub
import fetch_game_data
import sort_players
import squad_sim
import standard_numbers
from efootball_build import card_key, norm as _norm
from fetch_game_data import load_player_id_map, parse_line, replace_country_game_data, resolve_players_file
from gameplan.constants import DB_PATH
from jersey_fetch.players_file import country_display_name, local_position_role
from prune_unconsidered_standard import _resolve_input_player_id

CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"
PENDING_PATH = ROOT / "data" / "standard_pending.json"
ACTIONS = ("remove", "relink", "rating", "link", "unresolved", "ok")


class Stopped(Exception):
    pass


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


STRONG_TIERS = (
    ("exact name", lambda want, got: cardfetch.name_score(want, got) == 3),
    ("name tokens", lambda want, got: cardfetch.name_score(want, got) == 2),
    ("loose name", lambda want, got: cardfetch.loose_score(want, got) == 3),
    ("phonetic name", lambda want, got: cardfetch.name_score(want, got) == 1),
)


def _people(cards, pos):
    people = {}
    for c in cards:
        if c["pos"] == pos and c["type"] == "Standard":
            people.setdefault(cardfetch.base_id(c["id"]), []).append(c)
    return people


def _closest(cards, rating):
    level = int(float(rating))
    return min(cards, key=lambda c: (abs(c["ovr"] - level), cards.index(c)))


def match_card(cards, name, pos, rating):
    people = _people(cards, pos)
    for how, test in STRONG_TIERS:
        hits = [cs for cs in people.values() if any(test(name, c["name"]) for c in cs)]
        if len(hits) == 1:
            return {"card": _closest(hits[0], rating), "how": how}
        if hits:
            names = ", ".join(sorted(f"{cs[0]['name']} #{cs[0]['id']}" for cs in hits))
            return {"ambiguous": f"{how} matches {names}"}
    level = int(float(rating))
    weak = [c for cs in people.values() for c in cs
            if cardfetch.loose_score(name, c["name"]) >= 1 and abs(c["ovr"] - level) <= 1]
    if weak:
        return {"weak": ", ".join(f"{c['name']} #{c['id']} OVR {c['ovr']}" for c in weak)}
    return {}


def _label(row):
    return f"{row['name']} ({row['position']} {row['rating']:.2f})"


def sync_existing(country, dry_run=True):
    rows = load_standard_rows(country)
    cache = load_card_cache()
    aliases = load_aliases(country)
    lists = {}
    plan = []
    stopped = None
    for row in rows:
        if stopped:
            plan.append(_action("unresolved", row, reason=f"not checked: {stopped}"))
            continue
        try:
            plan.append(_plan_row(country, row, cache, aliases, lists))
        except (cardfetch.Unavailable, efhub.Blocked) as exc:
            site = "pesdb" if isinstance(exc, cardfetch.Unavailable) else "efHUB"
            stopped = f"{site} unavailable ({exc})"
            plan.append(_action("unresolved", row, reason=f"not checked: {stopped}"))
    return plan


def _action(kind, row, **extra):
    return {"action": kind, "line": row["line"], "name": row["name"], "pos": row["position"],
            "rating": round(float(row["rating"]), 2), **extra}


def _nation_list(country, pos, lists):
    if pos not in lists:
        lists[pos] = cardfetch.standard_cards(country, pos)
    return lists[pos]


def _plan_row(country, row, cache, aliases, lists):
    name, pos, rating = row["name"], row["position"], float(row["rating"])
    query = aliases.get(_norm(name), name)
    hit = cache.get(card_key(country, name, pos, "Standard", rating)) or {}
    old_id = str(hit["id"]) if hit.get("id") and hit.get("type", "Standard") == "Standard" else None
    nation_cards, info = _nation_list(country, pos, lists)
    weak_hints = []

    by_id = {c["id"]: c for c in nation_cards}
    if old_id and old_id in by_id:
        return _rate(row, by_id[old_id], old_id, "cache id on nation Standard list", query)
    found = match_card(nation_cards, query, pos, rating)
    if found.get("ambiguous"):
        return _action("unresolved", row, old_id=old_id,
                       reason=f"ambiguous on nation Standard list: {found['ambiguous']}")
    if found.get("card"):
        where = f"nation Standard list, {found['how']} '{found['card']['name']}'"
        return _relink_or_link(row, found["card"], old_id, where, query)
    if found.get("weak"):
        weak_hints.append(f"nation list: {found['weak']}")

    for term in cardfetch.search_terms(query):
        results, _info = cardfetch.cached_search(term, pos, "standard")
        ids = {c["id"]: c for c in results}
        if old_id and old_id in ids:
            return _rate(row, ids[old_id], old_id,
                         f"cache id found by name search '{term}' (listed outside nation list)", query)
        found = match_card(results, query, pos, rating)
        if found.get("ambiguous"):
            return _action("unresolved", row, old_id=old_id,
                           reason=f"ambiguous in name search '{term}': {found['ambiguous']}")
        if found.get("card"):
            where = f"name search '{term}', {found['how']} '{found['card']['name']}'"
            return _relink_or_link(row, found["card"], old_id, where, query)
        if found.get("weak"):
            weak_hints.append(f"search '{term}': {found['weak']}")

    if weak_hints:
        return _action("unresolved", row, old_id=old_id,
                       reason="no confident name match; possible: " + "; ".join(weak_hints)
                       + " (add a card_names.json alias to confirm)")
    if not old_id:
        return _action("unresolved", row,
                       reason=f"no Standard {pos} card matches the name on the nation list or in a "
                              f"name search (no cached card id, so not removed)")
    support = "old id not in the unavailable list either"
    for term in cardfetch.search_terms(query):
        gone, _info = cardfetch.cached_search(term, pos, "unavailable")
        if any(c["id"] == old_id for c in gone):
            support = f"old id listed as unavailable (search '{term}')"
            break
    truncated = " (nation list truncated)" if info.get("truncated") else ""
    return _action("remove", row, old_id=old_id,
                   reason=f"card #{old_id} not on nation Standard {pos} list{truncated} and no Standard "
                          f"{pos} card for the player in a cross-nationality name search; {support}")


def _name_note(query, card):
    if cardfetch.name_score(query, card["name"]) or cardfetch.loose_score(query, card["name"]):
        return ""
    return f"; pesdb name '{card['name']}' does not match"


def _efhub_rating(card):
    try:
        return efhub.cached_rating(card["id"], ovr=card["ovr"]), None
    except efhub.Blocked:
        raise
    except efhub.EfhubError as exc:
        return None, str(exc)


def _rate(row, card, card_id, why, query):
    new, err = _efhub_rating(card)
    common = {"old_id": card_id, "new_id": card_id, "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard")}
    if err:
        return _action("unresolved", row, **common, reason=f"{why}; efHUB rating failed: {err}")
    note = _name_note(query, card)
    if round(new, 2) != round(float(row["rating"]), 2):
        return _action("rating", row, **common, new_rating=round(new, 2), reason=f"efHUB rating; {why}{note}")
    return _action("ok", row, **common, new_rating=round(new, 2), reason=f"{why}{note}")


def _relink_or_link(row, card, old_id, where, query):
    new, err = _efhub_rating(card)
    common = {"old_id": old_id, "new_id": card["id"], "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard")}
    if err:
        return _action("unresolved", row, **common, reason=f"{where}; efHUB rating failed: {err}")
    common["new_rating"] = round(new, 2)
    changed = round(new, 2) != round(float(row["rating"]), 2)
    if old_id:
        return _action("relink", row, **common,
                       reason=f"cached card #{old_id} is not a Standard {row['position']} card any more; "
                              f"same player found on {where}")
    kind = "rating" if changed else "link"
    why = f"no cached card id; linked via {where}"
    return _action(kind, row, **common, seed=True, reason=f"efHUB rating; {why}" if changed else why)


def format_action(a):
    head = f"{a['name']} ({a['pos']} {a['rating']:.2f})"
    kind = a["action"]
    if kind == "rating":
        body = f"{head} -> {a['new_rating']:.2f}  #{a['new_id']} OVR {a['ovr']}"
    elif kind == "relink":
        body = f"{head} #{a['old_id']} -> #{a['new_id']} OVR {a['ovr']}, rating -> {a['new_rating']:.2f}"
    elif kind in ("link", "ok"):
        body = f"{head} #{a['new_id']} OVR {a['ovr']}"
    elif kind == "remove":
        body = f"{head} #{a['old_id']}"
    else:
        body = head + (f" #{a['old_id']}" if a.get("old_id") else "")
    return [f"  {kind:<10} {body}", f"  {'':<10}   {a['reason']}"]


BENCH = dict(squad_sim.BENCH_GROUPS)
INTERRUPTS = (cardfetch.Unavailable, efhub.Blocked, standard_numbers.Blocked)
SLIM_KEYS = ("name", "position", "rating", "card_type", "recent", "proficient_positions",
             "semiproficient_positions", "jersey")


def memory_db():
    src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    mem = sqlite3.connect(":memory:", isolation_level=None)
    try:
        src.backup(mem)
    finally:
        src.close()
    return mem


def planned_file_rows(country, plan):
    by_line = {a["line"]: a for a in plan}
    rows = []
    with open(resolve_players_file(country), encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            ok, data = parse_line(text, n)
            if not ok:
                raise ValueError(data["error"])
            a = by_line.get(n)
            if a and a["action"] == "remove":
                continue
            if a and a["action"] in ("rating", "relink", "link") and a.get("new_rating") is not None:
                data = {**data, "rating": a["new_rating"]}
            rows.append((n, data))
    return rows


def load_memory_game_data(conn, country, rows):
    name_map, ambiguous = load_player_id_map(conn)
    prepared = []
    for n, data in rows:
        pid = _resolve_input_player_id(conn, country, data, name_map, ambiguous, n)
        prepared.append((country, pid, data["position"], data["rating"], 1 if data["recent"] else 0,
                         data["card_type"], data["proficient_positions"], data["semiproficient_positions"]))
    replace_country_game_data(conn, country, prepared)


def _slim(occ):
    return None if occ is None else {k: occ[k] for k in SLIM_KEYS if k in occ}


def target_key(t):
    b = t["before"] or {}
    return f"{t['squad']}|{t['section']}|{t['slot']}|{b.get('name')}|{b.get('position')}|{b.get('rating')}"


def make_target(w, ref_sim, origin):
    t = {k: w[k] for k in ("squad", "section", "slot", "reason")}
    t.update(before=_slim(w["before"]), after=_slim(w["after"]), origin=origin)
    if w["section"] != "wildcard":
        sq = next(s for s in ref_sim["squads"] if s["name"] == w["squad"])
        t["compact"] = bool(sq["compact_bench"])
        t["ref"] = [{"slot": s["slot"], "occupant": _slim(s["occupant"])} for s in sq[w["section"]]]
    return t


def _squad(sim, name):
    return next((s for s in sim["squads"] if s["name"] == name), None)


def still_worse(t, sim):
    sq = _squad(sim, t["squad"])
    if sq is None:
        return False
    if t["section"] == "wildcard":
        i = int(t["slot"][4:]) - 1
        cur = sq["wildcards"] or []
        if i >= 1 + squad_sim._vacancies(sq):
            return False
        return i >= len(cur) or cur[i]["rating"] < t["before"]["rating"]
    if t["section"] == "starters":
        cur, rank = sq["starters"], squad_sim.starter_rank
    else:
        cur = sq["substitutes"] or []
        rank = squad_sim.bench_rank if t.get("compact") else squad_sim.sub_rank
    b = t["before"]
    found = squad_sim._compare_section(t["squad"], t["section"], t["ref"], cur, rank)
    return any(f["slot"] == t["slot"] and f["before"]["name"] == b["name"]
               and f["before"]["position"] == b["position"] for f in found)


def placements(sim, pid):
    out = []
    for i, sq in enumerate(sim["squads"]):
        for sec in ("starters", "substitutes"):
            for s in sq[sec] or []:
                if s["occupant"] and s["occupant"]["player_id"] == pid:
                    out.append((i, sec, s["slot"]))
        for o in sq["wildcards"] or []:
            if o and o["player_id"] == pid:
                out.append((i, "wildcard", "WILD"))
    return out


def target_positions(t):
    if t["section"] == "wildcard":
        return [None]
    if t.get("compact") and t["section"] == "substitutes":
        return sorted(BENCH[t["slot"]])
    return [t["slot"]]


def verdict(t, places):
    ti = squad_sim.SQUAD_NAMES.index(t["squad"])
    mine = [p for p in places if p[0] <= ti]
    if t["section"] == "wildcard":
        if any(p[0] == ti and p[1] == "wildcard" for p in mine):
            return "made"
        return "elsewhere" if mine else "out"
    labels = {t["slot"]}
    if t.get("compact") and t["section"] == "substitutes":
        labels |= BENCH[t["slot"]]
    if any(p[0] == ti and p[1] != "wildcard" and p[2] in labels for p in mine):
        return "made"
    if all(p[0] == ti and p[1] == "wildcard" for p in mine):
        return "out"
    return "elsewhere"


def _where(sim, places):
    if not places:
        return "not selected"
    return ", ".join(f"{sim['squads'][i]['name']} {sec} {slot}" for i, sec, slot in places)


def describe_target(t):
    head = f"{t['squad']} {t['section']} {t['slot']}"
    brief = squad_sim._brief
    return f"{head}: {brief(t['before'])} -> {brief(t['after'])} [{t['reason']}] ({t['origin']})"


def load_pending():
    try:
        with open(PENDING_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_pending(data):
    PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(PENDING_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, PENDING_PATH)


TIERS = ("main", "proficient", "semi")
TIER_NAMES = {"main": "main", "proficient": "proficient", "semi": "semi-proficient"}
TIER_CASE = {"main": "", "proficient": " with {slot} proficient", "semi": " with {slot} semi-proficient"}


def in_tier(kind, slot, prof, semi):
    if kind == "proficient":
        return slot in prof
    if kind == "semi":
        return slot in semi and slot not in prof
    return True


def best_case(kind, card, slot):
    if kind == "proficient":
        return [card["pos"], slot], []
    if kind == "semi":
        return [card["pos"]], [slot]
    return [card["pos"]], []


class Search:
    def __init__(self, country, plan, dry_run=True, out=print):
        self.country = country
        self.dry_run = dry_run
        self.out = out
        self.group = squad_sim.country_group(country)
        self.label = country_display_name(country)
        self.plan = plan
        self.conn = memory_db()
        self.rows = planned_file_rows(country, plan)
        load_memory_game_data(self.conn, country, self.rows)
        self.aliases = load_aliases(country)
        self.file_ids, self.file_by_pos = self._file_index()
        self.lists = {}
        self.ratings = {}
        self.planned = []
        self.planned_ids = set()
        self.queue = []
        self.seen = set()
        self.incomplete = []
        self.sim = self.simulate()

    def _file_index(self):
        cache = load_card_cache()
        ids = {str(a[k]) for a in self.plan for k in ("old_id", "new_id") if a.get(k)}
        by_pos = {}
        for _n, r in self.rows:
            hit = cache.get(card_key(self.country, r["name"], r["position"], r["card_type"], r["rating"]))
            if hit and hit.get("id"):
                ids.add(str(hit["id"]))
            by_pos.setdefault(r["position"], []).append(r)
        return ids, by_pos

    def simulate(self):
        return squad_sim.simulate(self.conn, self.country, group=self.group)

    def baseline(self):
        folder = os.path.dirname(resolve_players_file(self.country))
        with open(os.path.join(folder, f"{self.country}.txt"), encoding="utf-8") as fh:
            text = fh.read()
        rows = squad_sim.load_players_rows(self.country)
        base = squad_sim.parse_squad_file(text, rows, country=self.country, group=self.group, strict=False)
        cache = load_card_cache()
        for sq in base["squads"]:
            occs = [s["occupant"] for s in sq["starters"] + (sq["substitutes"] or [])] + (sq["wildcards"] or [])
            for occ in occs:
                if occ and not occ["card_type"]:
                    occ["card_type"], how = self._guess_type(occ, cache)
                    self.out(f"  {'baseline':<10} {occ['name']} ({occ['position']} {occ['rating']:.2f}) is not in "
                             f"the players file; card type {occ['card_type']} ({how})")
        return base

    def _guess_type(self, occ, cache):
        prefix = f"{self.country}|{_norm(occ['name'])}|{occ['position']}|"
        level = str(int(occ["rating"]))
        groups = {k.split("|")[3] for k in cache
                  if k.startswith(prefix) and k.split("|")[4] in ("", level)}
        if len(groups) == 1:
            group = groups.pop()
            return ("Epic" if group == "EpicBigTime" else group), "from card_cache.json"
        return "Epic", "unknown, ranked as non-Standard"

    def in_file(self, card):
        if card["id"] in self.file_ids:
            return f"card #{card['id']} already linked to a players-file row"
        for r in self.file_by_pos.get(card["pos"], []):
            q = self.aliases.get(_norm(r["name"]), r["name"])
            if cardfetch.name_score(q, card["name"]) >= 2 or cardfetch.loose_score(q, card["name"]) == 3:
                return f"players file has {r['name']} ({r['position']} {r['card_type']} {r['rating']:.2f})"
        return None

    def cards_at(self, positions):
        out, seen = [], set()
        for pos in positions:
            if pos not in self.lists:
                self.lists[pos] = cardfetch.standard_cards(self.country, pos)[0]
            for c in self.lists[pos]:
                if c["id"] not in seen and c.get("type", "Standard") == "Standard":
                    seen.add(c["id"])
                    out.append(c)
        return sorted(out, key=lambda c: -c["ovr"])

    def efhub_entry(self, card):
        cid = str(card["id"])
        if cid not in self.ratings:
            self.ratings[cid] = efhub.cached_entry(cid, ovr=card["ovr"], need_positions=True)
        e = self.ratings[cid]
        return float(e["rating"]), list(e["prof"]), list(e["semi"])

    def free_number(self):
        held = {r[0] for r in self.conn.execute(
            "SELECT DISTINCT j.number FROM jersey j JOIN game_data g ON g.player_id = j.player_id "
            "WHERE g.country = ?", (self.country,))}
        return next(n for n in range(1, 1000) if n not in held)

    def _insert_card(self, pid, card, rating, prof, semi):
        self.conn.execute(
            "INSERT OR REPLACE INTO game_data (country, player_id, position, rating, recent, card_type, "
            "proficient_positions, semiproficient_positions) VALUES (?, ?, ?, ?, 0, 'Standard', ?, ?)",
            (self.country, pid, card["pos"], rating, ",".join(prof), ",".join(semi)))

    def probe(self, card, rating, prof, semi):
        pid = f"fill-{card['id']}"
        c = self.conn
        c.execute("SAVEPOINT probe")
        try:
            c.execute("INSERT OR REPLACE INTO players (player_id, name) VALUES (?, ?)", (pid, card["name"]))
            c.execute("DELETE FROM jersey WHERE player_id = ?", (pid,))
            c.execute("INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, 0, NULL, ?, ?)",
                      (pid, self.label, self.free_number()))
            self._insert_card(pid, card, rating, prof, semi)
            sim = self.simulate()
        finally:
            c.execute("ROLLBACK TO probe")
            c.execute("RELEASE probe")
        return sim, placements(sim, pid)

    def numbers(self, card):
        return asyncio.run(standard_numbers.check_cards(self.country, [card]))[str(card["id"])]

    def add(self, card, rating, prof, semi, nums, outcome, t):
        pid = str(nums["tm_id"])
        dup = self.conn.execute(
            "SELECT 1 FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
            (self.country, pid, card["pos"])).fetchone()
        if dup:
            return None
        disk = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        try:
            prow = disk.execute("SELECT name FROM players WHERE player_id = ?", (pid,)).fetchone()
            jrows = disk.execute("SELECT idx, season, country, number FROM jersey WHERE player_id = ?",
                                 (pid,)).fetchall()
        finally:
            disk.close()
        c = self.conn
        c.execute("BEGIN")
        if prow:
            c.execute("INSERT OR REPLACE INTO players (player_id, name) VALUES (?, ?)", (pid, prow[0]))
        elif not c.execute("SELECT 1 FROM players WHERE player_id = ?", (pid,)).fetchone():
            c.execute("INSERT INTO players (player_id, name) VALUES (?, ?)", (pid, card["name"]))
        c.execute("DELETE FROM jersey WHERE player_id = ?", (pid,))
        c.executemany("INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, ?, ?, ?, ?)",
                      [(pid, *row) for row in jrows])
        self._insert_card(pid, card, rating, prof, semi)
        c.execute("COMMIT")
        tm_name = c.execute("SELECT name FROM players WHERE player_id = ?", (pid,)).fetchone()[0]
        before = self.sim
        self.sim = self.simulate()
        places = placements(self.sim, pid)
        self.planned.append({
            "name": card["name"], "tm_name": tm_name, "tm_id": pid, "pos": card["pos"],
            "rating": round(rating, 2), "recent": False, "card_id": card["id"], "ovr": card["ovr"],
            "max": card.get("max", card["ovr"]), "type": card.get("type", "Standard"),
            "prof": prof, "semi": semi, "numbers": nums["numbers"], "outcome": outcome,
            "target": f"{t['squad']} {t['section']} {t['slot']}", "where": _where(self.sim, places),
        })
        self.planned_ids.add(card["id"])
        for w in squad_sim.worse_slots(before, self.sim):
            self.enqueue(make_target(w, before, f"knock-on of {card['name']} #{card['id']}"))
        return places

    def enqueue(self, t, front=False):
        k = target_key(t)
        if k in self.seen:
            return
        self.seen.add(k)
        if front:
            self.queue.insert(0, t)
        else:
            self.queue.append(t)

    def log(self, card, outcome, detail=""):
        rating = f" {card['_rating']:.2f}" if card.get("_rating") is not None else ""
        self.out(f"      {outcome:<24} {card['name']} ({card['pos']} OVR {card['ovr']}{rating}) "
                 f"#{card['id']}{(' - ' + detail) if detail else ''}")

    def tiers(self, t):
        positions = target_positions(t)
        if t["section"] == "wildcard" or t.get("compact"):
            return [("main", positions)]
        kinds = TIERS if t["section"] == "substitutes" else TIERS[:2]
        return [(k, positions) for k in kinds]

    def tier_cards(self, kind, positions):
        if kind == "main":
            return self.cards_at(positions)
        return [c for c in self.cards_at([None]) if c["pos"] not in positions]

    def known_positions(self, card):
        cid = str(card["id"])
        e = self.ratings.get(cid)
        if e is None:
            e = efhub.load_cache().get(str(int(cid)))
            if efhub._entry_due(e, card["ovr"], date.today()):
                return None
        if not (isinstance(e.get("prof"), list) and isinstance(e.get("semi"), list)):
            return None
        return list(e["prof"]), list(e["semi"])

    def run_target(self, t):
        self.out(f"  target  {describe_target(t)}")
        if not still_worse(t, self.sim):
            self.out("      resolved: no longer worse than its reference after earlier additions")
            return
        for i, (kind, positions) in enumerate(self.tiers(t)):
            if i and not still_worse(t, self.sim):
                self.out("      resolved: no longer worse after earlier additions in this search")
                return
            result = self.walk(t, kind, positions)
            if result == "resolved":
                return
            if result:
                self.same_whole_number(*result, t, kind, positions)
                return
        self.out("      every tier walked; slot left as it is")

    def walk(self, t, kind, positions):
        slot = positions[0]
        scope = "all positions" if positions == [None] else "/".join(positions)
        cands = self.tier_cards(kind, positions)
        if kind == "main":
            self.out(f"      tier main {scope}: {len(cands)} cards, walking by OVR")
        else:
            known = [self.known_positions(c) for c in cands
                     if c["id"] not in self.planned_ids and not self.in_file(c)]
            listed = sum(1 for k in known if k and in_tier(kind, slot, *k))
            unlisted = sum(1 for k in known if k and not in_tier(kind, slot, *k))
            self.out(f"      tier {TIER_NAMES[kind]} {scope}: {len(cands)} cards at other main positions, "
                     f"{len(known)} not in the players file ({listed} known to list {slot}, {unlisted} known "
                     f"not to, {len(known) - listed - unlisted} unchecked), walking by OVR")
        skipped_in_file = []
        not_listed = 0
        result = None
        for card in cands:
            card = dict(card)
            if card["id"] in self.planned_ids:
                continue
            why = self.in_file(card)
            if why:
                skipped_in_file.append(f"{card['name']} #{card['id']} ({why})")
                continue
            if kind != "main":
                known = self.known_positions(card)
                if known and not in_tier(kind, slot, *known):
                    not_listed += 1
                    continue
            best = card["ovr"] + 1.99
            sim, places = self.probe(card, best, *best_case(kind, card, slot))
            v = verdict(t, places)
            if v == "out":
                self.log(card, "pre-screen stop", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)} + "
                         f"unique number: {_where(sim, places)}; lower OVR cannot do better")
                break
            try:
                rating, prof, semi = self.efhub_entry(card)
            except efhub.Blocked:
                raise
            except efhub.EfhubError as exc:
                if v == "elsewhere":
                    self.log(card, "bonus efHUB error", f"best case lands {_where(sim, places)}; {exc}")
                else:
                    self.log(card, "skipped efHUB error", str(exc))
                continue
            card["_rating"] = rating
            if not in_tier(kind, slot, prof, semi):
                self.log(card, f"skipped not {TIER_NAMES[kind]}", f"efHUB positions "
                         f"{efhub.format_positions(prof)}, {efhub.format_positions(semi)}")
                continue
            if v == "elsewhere":
                hit = self.bonus(card, rating, prof, semi, _where(sim, places), t)
                if hit == "made":
                    result = (card, rating)
                    break
                if hit == "resolved":
                    self.out("      resolved: target no longer worse after the bonus card")
                    result = "resolved"
                    break
                continue
            sim, places = self.probe(card, rating, prof, semi)
            if verdict(t, places) != "made":
                if not places:
                    self.log(card, "skipped exact rating", "exact rating + unique number: not selected")
                    continue
                exact = _where(sim, places)
                hit = self.bonus_add(card, rating, prof, semi, exact,
                                     f"best case reaches the target; exact rating lands {exact}", t)
                if hit == "made":
                    result = (card, rating)
                    break
                if hit == "resolved":
                    self.out("      resolved: target no longer worse after the bonus card")
                    result = "resolved"
                    break
                continue
            nums = self.numbers(card)
            if nums.get("transient"):
                self.log(card, "skipped transient", f"{nums['note']}; target kept pending")
                self.incomplete.append(t)
                continue
            if not nums["usable"]:
                self.log(card, "skipped no numbers", f"{nums['status']}: {nums['note']}")
                continue
            places = self.add(card, rating, prof, semi, nums, "tried", t)
            if places is None:
                self.log(card, "skipped duplicate", f"Transfermarkt id {nums['tm_id']} already has a "
                         f"{card['pos']} row in the players file")
                continue
            if verdict(t, places) == "made":
                self.planned[-1]["outcome"] = "made it"
                self.log(card, "added made it", f"numbers {nums['numbers']}; {_where(self.sim, places)}")
                result = (card, rating)
                break
            self.log(card, "kept tried", f"numbers {nums['numbers']}; with real numbers: "
                     f"{_where(self.sim, places)}")
        else:
            self.out(f"      tier {TIER_NAMES[kind]} {scope}: candidates exhausted")
        if skipped_in_file:
            self.out(f"      already in players file: {len(skipped_in_file)} ("
                     + "; ".join(skipped_in_file[:6]) + (" ..." if len(skipped_in_file) > 6 else "") + ")")
        if not_listed:
            self.out(f"      not listing {slot} as {TIER_NAMES[kind]} (efHUB positions already known): {not_listed}")
        return result

    def bonus(self, card, rating, prof, semi, best, t):
        sim, places = self.probe(card, rating, prof, semi)
        if not places:
            self.log(card, "skipped bonus exact", f"best case lands {best}, not the target; exact rating "
                     f"+ unique number: not selected")
            return None
        return self.bonus_add(card, rating, prof, semi, _where(sim, places), f"best case lands {best}", t)

    def bonus_add(self, card, rating, prof, semi, exact, why, t):
        nums = self.numbers(card)
        if nums.get("transient"):
            self.log(card, "skipped bonus transient", f"exact rating lands {exact}; {nums['note']}; "
                     f"target kept pending")
            self.incomplete.append(t)
            return None
        if not nums["usable"]:
            self.log(card, "skipped bonus no numbers", f"exact rating lands {exact}; "
                     f"{nums['status']}: {nums['note']}")
            return None
        reason = f"bonus while searching {t['squad']} {t['section']} {t['slot']}: {why}"
        places = self.add(card, rating, prof, semi, nums, "bonus", t)
        if places is None:
            self.log(card, "skipped duplicate", f"Transfermarkt id {nums['tm_id']} already has a "
                     f"{card['pos']} row in the players file")
            return None
        p = self.planned[-1]
        p["target"] = reason
        where = _where(self.sim, places)
        if verdict(t, places) == "made":
            p["outcome"] = "made it"
            self.log(card, "added made it", f"numbers {nums['numbers']}; {where} ({why})")
            return "made"
        if not places:
            p["outcome"] = "tried (bonus)"
            self.log(card, "kept tried bonus", f"numbers {nums['numbers']}; {why}; with "
                     f"real numbers: not selected")
        else:
            self.log(card, "added bonus", f"numbers {nums['numbers']}; lands {where} ({why})")
        if not still_worse(t, self.sim):
            return "resolved"
        return None

    def same_whole_number(self, card, rating, t, kind="main", positions=None):
        level = math.floor(round(rating, 2))
        slot = (positions or [card["pos"]])[0]
        pool = self.cards_at([card["pos"]]) if kind == "main" else self.tier_cards(kind, positions)
        for c in pool:
            c = dict(c)
            if c["id"] in self.planned_ids or abs(c["ovr"] - level) > 1 or self.in_file(c):
                continue
            if kind != "main":
                known = self.known_positions(c)
                if known and not in_tier(kind, slot, *known):
                    continue
            try:
                r, prof, semi = self.efhub_entry(c)
            except efhub.Blocked:
                raise
            except efhub.EfhubError as exc:
                self.log(c, "same level efHUB error", str(exc))
                continue
            c["_rating"] = r
            if math.floor(round(r, 2)) != level or not in_tier(kind, slot, prof, semi):
                continue
            nums = self.numbers(c)
            if nums.get("transient"):
                self.log(c, "same level transient", nums["note"])
                self.incomplete.append(t)
                continue
            if not nums["usable"]:
                self.log(c, "same level no numbers", f"{nums['status']}: {nums['note']}")
                continue
            places = self.add(c, r, prof, semi, nums, "same whole number", t)
            if places is None:
                self.log(c, "skipped duplicate", f"Transfermarkt id {nums['tm_id']} already in file")
                continue
            self.log(c, "added same whole number", f"numbers {nums['numbers']}; {_where(self.sim, places)}")

    def run(self):
        pending = load_pending().get(self.country, {})
        for t in pending.get("targets", []):
            t = {k: v for k, v in t.items() if k != "dry_run"}
            t["origin"] = f"pending since {pending.get('t', '?')}"
            self.enqueue(t)
        base = self.baseline()
        worse = squad_sim.worse_slots(base, self.sim)
        for w in worse:
            self.enqueue(make_target(w, base, "baseline"))
        self.out(f"  {'worse':<10} {len(worse)} slot(s) worse than {self.country}.txt"
                 + (f", {len(self.queue) - len(worse)} pending target(s) resumed" if pending else ""))
        stopped = None
        while self.queue:
            t = self.queue[0]
            try:
                self.run_target(t)
            except INTERRUPTS as exc:
                stopped = f"{type(exc).__module__}.{type(exc).__name__}: {exc}"
                break
            self.queue.pop(0)
        left = self.queue + [t for t in self.incomplete if t not in self.queue]
        self.update_pending(left, pending)
        if stopped:
            self.out(f"  STOPPED  {stopped}; {len(left)} target(s) saved to {PENDING_PATH.name}")
        return {"worse": worse, "planned": self.planned, "stopped": stopped, "pending": left}

    def update_pending(self, left, previous):
        data = load_pending()
        kept = [] if not self.dry_run else [t for t in previous.get("targets", []) if not t.get("dry_run")]
        if left:
            keys = {target_key(t) for t in kept}
            kept += [{**t, "dry_run": self.dry_run} for t in left if target_key(t) not in keys]
        if kept:
            data[self.country] = {"t": date.today().isoformat(), "targets": kept}
        elif self.country in data:
            del data[self.country]
        else:
            return
        save_pending(data)


def format_planned(p):
    return (f"  {p['outcome']:<18} {p['name']}, {p['pos']}, {p['rating']:.2f}, {p['recent']}, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}  "
            f"card #{p['card_id']} TM {p['tm_id']} '{p['tm_name']}' numbers {p['numbers']} "
            f"(for {p['target']}; lands {p['where']})")


RERATED = ("rating", "relink", "link")


class WriteFailed(Exception):
    pass


def _read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _atomic_bytes(path, data, sort=False):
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
        _atomic_bytes(path, data)


def _json_bytes(data, newline):
    return (json.dumps(data, ensure_ascii=False, indent=1) + ("\n" if newline else "")).encode("utf-8")


def row_text(p):
    return (f"{p['tm_name']}, {p['pos']}, {p['rating']:.2f}, {p['recent']}, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}")


def _set_rating(line, rating):
    parts = line.split(",")
    lead = parts[2][: len(parts[2]) - len(parts[2].lstrip())]
    parts[2] = f"{lead}{rating:.2f}"
    return ",".join(parts)


def players_content(path, plan, added):
    by_line = {a["line"]: a for a in plan}
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    out, counts = [], {"removed": 0, "updated": 0, "relinked": 0}
    for n, line in enumerate(lines, start=1):
        a = by_line.get(n)
        if a and a["action"] in RERATED + ("remove",):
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
            if a["action"] == "relink":
                counts["relinked"] += 1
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
                pid = _resolve_input_player_id(conn, country, data, name_map, ambiguous, 0)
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


def update_card_names(country, added, raw):
    data = json.loads(raw) if raw else {}
    nation = data.setdefault(country, {})
    known = {_norm(k): k for k in nation}
    added_names, notes = [], []
    for p in added:
        if not needs_alias(p["tm_name"], p["name"]):
            continue
        k = known.get(_norm(p["tm_name"]))
        if k is None:
            nation[p["tm_name"]] = p["name"]
            known[_norm(p["tm_name"])] = p["tm_name"]
            added_names.append(f"{p['tm_name']} -> {p['name']}")
        elif _norm(nation[k]) != _norm(p["name"]):
            notes.append(f"card_names.json already maps {k} -> {nation[k]}, not {p['name']}; left as is")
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
        if a["action"] not in RERATED or a.get("new_rating") is None:
            continue
        new_key = card_key(country, a["name"], a["pos"], "Standard", a["new_rating"])
        if new_key != old_key:
            moved = cards.pop(old_key, None)
            miss.pop(old_key, None)
            if moved is not None:
                cards[new_key] = moved
                stats["rekeyed"] += 1
        if a["action"] == "relink" or a.get("seed"):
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


def reload_nation(country):
    old_argv = sys.argv[:]
    try:
        sys.argv[:] = [str(ROOT / "scripts" / "fetch_game_data.py"), country]
        fetch_game_data.main()
    finally:
        sys.argv[:] = old_argv


def write_changes(country, plan, planned, pending_before, out=print):
    players_path = resolve_players_file(country)
    added, skipped = check_added(country, planned)
    for p, why in skipped:
        out(f"  {'skipped':<10} {row_text(p)}  card #{p['card_id']}: {why}")
    changes = [a for a in plan if a["action"] == "remove"
               or (a["action"] in RERATED and a.get("new_rating") is not None
                   and (a["new_rating"] != a["rating"] or a["action"] == "relink" or a.get("seed")))]
    if not changes and not added:
        out(f"  {'write':<10} nothing to write")
        return 0
    originals = {path: _read_bytes(path) for path in (players_path, CARD_CACHE_PATH, CARD_NAMES_PATH)}
    content, counts = players_content(players_path, plan, added)
    cache, stats, seeded = update_card_cache(country, plan, added, originals[CARD_CACHE_PATH],
                                             date.today().isoformat())
    names, alias_added, notes = update_card_names(country, added, originals[CARD_NAMES_PATH])
    for note in notes:
        out(f"  {'names':<10} {note}")
    names_newline = originals[CARD_NAMES_PATH] is None or originals[CARD_NAMES_PATH].endswith(b"\n")
    cache_newline = bool(originals[CARD_CACHE_PATH]) and originals[CARD_CACHE_PATH].endswith(b"\n")
    try:
        _atomic_bytes(players_path, content.encode("utf-8"), sort=True)
        _atomic_bytes(CARD_CACHE_PATH, _json_bytes(cache, cache_newline))
        if alias_added:
            _atomic_bytes(CARD_NAMES_PATH, _json_bytes(names, names_newline))
        reload_nation(country)
    except BaseException as exc:
        for path, data in originals.items():
            _restore(path, data)
        _restore(PENDING_PATH, pending_before)
        reason = f"exit {exc.code}" if isinstance(exc, SystemExit) else f"{type(exc).__name__}: {exc}"
        out(f"  {'write':<10} FAILED ({reason}); restored {os.path.basename(players_path)}, "
            f"{CARD_CACHE_PATH.name}, {CARD_NAMES_PATH.name} and {PENDING_PATH.name}")
        return 1
    for key, entry, how in seeded:
        out(f"  {'cache':<10} {how} {key} #{entry['id']} {entry['rating']}")
    for a in alias_added:
        out(f"  {'names':<10} added {a}")
    out(f"  {'write':<10} {os.path.basename(players_path)}: +{len(added)} added, -{counts['removed']} removed, "
        f"{counts['updated']} rating(s) updated, {counts['relinked']} relinked; {CARD_CACHE_PATH.name}: "
        f"{stats['seeded']} seeded, {stats['kept']} already seeded, {stats['rekeyed']} re-keyed, "
        f"{stats['rerated']} rating field(s) updated, {stats['dropped']} dropped; "
        f"{CARD_NAMES_PATH.name}: {len(alias_added)} added")
    return 0


ESPN_TIERS = (
    ("exact name", lambda want, got: cardfetch.name_score(want, got) == 3),
    ("name tokens", lambda want, got: _full_tokens_match(want, got)),
    ("loose name", lambda want, got: cardfetch.loose_score(want, got) == 3),
    ("phonetic name", lambda want, got: cardfetch.name_score(want, got) == 1),
)


def _full_tokens_match(want, got):
    a, b = cardfetch.norm(want).split(), cardfetch.norm(got).split()
    if not a or not b or any(len(t) == 1 for t in a + b):
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return cardfetch._tokens_match(short, long)


def espn_match_names(aliases):
    clean = [a for a in sorted(aliases) if cardfetch.norm(a) and all(len(t) > 1 for t in cardfetch.norm(a).split())]
    multi = [a for a in clean if len(cardfetch.norm(a).split()) > 1]
    return multi or clean or sorted(aliases)


def _surname(name):
    tokens = cardfetch.norm(name).split()
    return tokens[-1] if tokens else ""


def espn_search_terms(names):
    ordered = sorted(names, key=lambda n: (-len(n.split()), n))
    terms = ordered + [_surname(n) for n in ordered if len(_surname(n)) >= 4]
    return list(dict.fromkeys(terms))


def _espn_hits(cards, names):
    people = {}
    for c in cards:
        if c["type"] == "Standard":
            group = people.setdefault(cardfetch.base_id(c["id"]), {})
            group.setdefault(c["id"], c)
    for how, test in ESPN_TIERS:
        hits = {b: list(cs.values()) for b, cs in people.items()
                if any(test(n, c["name"]) for n in names for c in cs.values())}
        if hits:
            return how, hits
    return None, {}


def _espn_weak(cards, names):
    return sorted({f"{c['name']} #{c['id']} {c['pos']}" for c in cards if c["type"] == "Standard"
                   and any(cardfetch.loose_score(_surname(n), c["name"]) >= 1 for n in names)})


def _card_roles(card, entry=None):
    roles = {local_position_role(card["pos"])}
    if entry:
        roles |= {local_position_role(p) for p in entry["prof"] + entry["semi"]}
    return roles - {None}


def _efhub_entry(card):
    return efhub.cached_entry(card["id"], ovr=card["ovr"], need_positions=True)


def espn_lookup(country, espn_player, existing_names, nation_cards):
    names = espn_match_names(espn_player["aliases"])
    role = espn_player.get("role")
    base = {"espn": names[0], "role": role, "jersey": espn_player.get("jersey"), "names": names}
    for row_name in existing_names:
        if any(test(n, row_name) for n in names for _how, test in ESPN_TIERS[:3]):
            return {**base, "outcome": "existing",
                    "reason": f"name matches existing row '{row_name}' (ESPN match failed; check aliases or role)"}
    sources = [("nation Standard list", lambda: nation_cards)]
    sources += [(f"name search '{t}'", lambda t=t: cardfetch.cached_search(t, None, "standard")[0])
                for t in espn_search_terms(names)]
    weak, searched = [], []
    for where, load in sources:
        cards = load()
        searched.append(where)
        how, hits = _espn_hits(cards, names)
        if not hits:
            weak += _espn_weak(cards, names)
            continue
        fits = {b: cs for b, cs in hits.items() if not role or any(role in _card_roles(c) for c in cs)}
        if not fits and role:
            fits = {b: cs for b, cs in hits.items() if any(role in _card_roles(c, _efhub_entry(c)) for c in cs)}
        label = ", ".join(sorted(f"{c['name']} #{c['id']} {c['pos']}" for cs in hits.values() for c in cs))
        if not fits:
            return {**base, "outcome": "role", "reason": f"{where}, {how}: {label}; card positions do not fit "
                                                          f"ESPN role {role}"}
        if len(fits) > 1 or len(next(iter(fits.values()))) > 1:
            label = ", ".join(sorted(f"{c['name']} #{c['id']} {c['pos']}" for cs in fits.values() for c in cs))
            return {**base, "outcome": "ambiguous", "reason": f"{where}, {how}: {label}"}
        card = next(iter(fits.values()))[0]
        entry = _efhub_entry(card)
        if role and role not in _card_roles(card, entry):
            return {**base, "outcome": "role", "reason": f"{where}, {how}: {label}; card positions do not fit "
                                                          f"ESPN role {role}"}
        return {**base, "outcome": "add", "card": card, "rating": round(float(entry["rating"]), 2),
                "prof": list(entry["prof"]), "semi": list(entry["semi"]), "how": how, "where": where}
    if weak:
        return {**base, "outcome": "ambiguous",
                "reason": "no confident name match; possible: " + "; ".join(dict.fromkeys(weak))
                          + " (add an alias to confirm)"}
    return {**base, "outcome": "none", "reason": "no Standard card on pesdb (" + ", ".join(searched) + ")"}


def espn_row(p):
    return (f"{p['name']}, {p['pos']}, {p['rating']:.2f}, True, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}")


def seed_espn_caches(country, added, out=print):
    if not added:
        return
    raw_cache, raw_names = _read_bytes(CARD_CACHE_PATH), _read_bytes(CARD_NAMES_PATH)
    cache, stats, seeded = update_card_cache(country, [], added, raw_cache, date.today().isoformat())
    names, alias_added, notes = update_card_names(country, added, raw_names)
    _atomic_bytes(CARD_CACHE_PATH, _json_bytes(cache, bool(raw_cache) and raw_cache.endswith(b"\n")))
    if alias_added:
        _atomic_bytes(CARD_NAMES_PATH, _json_bytes(names, raw_names is None or raw_names.endswith(b"\n")))
    for key, entry, how in seeded:
        out(f"  {'cache':<10} {how} {key} #{entry['id']} {entry['rating']}")
    for a in alias_added:
        out(f"  {'names':<10} added {a}")
    for note in notes:
        out(f"  {'names':<10} {note}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sync and auto-fill Standard rows.")
    parser.add_argument("country")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    country = os.path.basename(os.path.normpath(args.country.strip()))
    pesdb0, efhub0 = len(cardfetch.REQUEST_LOG), len(efhub.REQUEST_LOG)
    plan = sync_existing(country, dry_run=args.dry_run)
    for kind in ACTIONS:
        if kind == "ok" and not args.verbose:
            continue
        for a in (a for a in plan if a["action"] == kind):
            print("\n".join(format_action(a)))
    counts = ", ".join(f"{sum(a['action'] == k for a in plan)} {k}" for k in ACTIONS)
    verb = "would sync" if args.dry_run else "syncing"
    print(f"  {'standard':<10} {verb} {len(plan)} Standard row(s): {counts}")
    pesdb1, efhub1 = len(cardfetch.REQUEST_LOG), len(efhub.REQUEST_LOG)
    print(f"  {'requests':<10} step A: pesdb {pesdb1 - pesdb0}, efHUB {efhub1 - efhub0}")
    tm0 = standard_numbers.STATS["tm_id_searches"] + standard_numbers.STATS["tm_scrapes"]
    pending_before = _read_bytes(PENDING_PATH)
    result = Search(country, plan, dry_run=args.dry_run).run()
    for p in result["planned"]:
        print(format_planned(p))
    print(f"  {'search':<10} {len(result['worse'])} worse slot(s), {len(result['planned'])} planned row(s), "
          f"{len(result['pending'])} target(s) pending")
    tm1 = standard_numbers.STATS["tm_id_searches"] + standard_numbers.STATS["tm_scrapes"]
    print(f"  {'requests':<10} steps B-D: pesdb {len(cardfetch.REQUEST_LOG) - pesdb1}, "
          f"efHUB {len(efhub.REQUEST_LOG) - efhub1}, Transfermarkt {tm1 - tm0} "
          f"({standard_numbers.STATS['tm_id_searches']} id searches, "
          f"{standard_numbers.STATS['tm_scrapes']} scrapes)")
    if args.dry_run:
        return plan, result
    code = write_changes(country, plan, result["planned"], pending_before)
    if code:
        raise SystemExit(code)
    return plan, result


if __name__ == "__main__":
    main()
