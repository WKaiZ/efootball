import heapq
import math
import os
import sqlite3
from datetime import date
from functools import cached_property

import cardfetch
import efhub
import fetch_game_data
import squad_sim
import standard_numbers
from common.paths import DB_PATH
from efootball_build import card_key, norm as _norm
from fetch_game_data import (
    load_player_id_map, parse_line, replace_country_game_data, resolve_players_file, resolve_row_id
)
from gameplan import compare
from gameplan.constants import SUB_WING_SLOTS
from gameplan.snapshot import parse_squad_text
from jersey_fetch import lineup
from jersey_fetch.names import normalize_name
from jersey_fetch.players_file import country_display_name
from jersey_fetch.storage import seed_jersey
from standard.cards import (
    cached_data_only, current_iter, data_only_text, efhub_entry, main_position, outfield_gk_familiarity,
    positions_change, split_csv
)
from standard.data import load_aliases, load_card_cache, load_pending, save_pending
from standard.matching import known_club, pick_new_name, tm_club
from standard.sync import relink_text
from standard.targets import (
    describe_places, describe_target, landed, make_target, no_numbers_text, numbers_text, placements, short_occupant,
    short_target, special_wildcard, still_open, target_key, target_positions, upgrade_targets, verdict
)


INTERRUPTS = (cardfetch.Unavailable, efhub.Blocked, standard_numbers.Blocked)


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
            if a and a.get("new_prof") is not None:
                data = {**data, "proficient_positions": ",".join(a["new_prof"]),
                        "semiproficient_positions": ",".join(a["new_semi"])}
            if a and a.get("rename"):
                data = {**data, "name": a["rename"]["to"]}
            if a and a.get("new_pos"):
                data = {**data, "position": a["new_pos"]}
            rows.append((n, data))
    return rows


def load_memory_game_data(conn, country, rows):
    name_map, ambiguous = load_player_id_map(conn)
    prepared = []
    for n, data in rows:
        pid = resolve_row_id(conn, country, data, name_map, ambiguous, n)
        prepared.append((country, pid, data["position"], data["rating"], 1 if data["recent"] else 0,
                         data["card_type"], data["proficient_positions"], data["semiproficient_positions"]))
    replace_country_game_data(conn, country, prepared)
    return {n: str(p[1]) for (n, _d), p in zip(rows, prepared)}


TIERS = ("main", "proficient", "semi")
TIER_NAMES = {"main": "main", "proficient": "proficient", "semi": "semi-proficient"}
TIER_CASE = {"main": "", "proficient": " with {slot} proficient", "semi": " with {slot} semi-proficient"}


def in_tier(kind, slots, prof, semi):
    if kind == "proficient":
        return any(s in prof for s in slots)
    if kind == "semi":
        return any(s in semi for s in slots) and not any(s in prof for s in slots)
    return True


def best_case(kind, card, slots):
    if kind == "proficient":
        return [card["pos"], *slots], []
    if kind == "semi":
        return [card["pos"]], list(slots)
    return [card["pos"]], []


def merge_by_ovr(iters):
    seen = set()
    for c in heapq.merge(*iters, key=lambda c: -c["ovr"]):
        if c["id"] not in seen:
            seen.add(c["id"])
            yield c


class Search:
    verbose = False
    header = None
    probe_as = ""
    row_pids = {}
    rows = ()
    row_card = {}
    plan = ()
    sim = {"squads": [None]}

    def __init__(self, country, plan, dry_run=True, out=print, verbose=False):
        self.country = country
        self.dry_run = dry_run
        self.out = out
        self.verbose = verbose
        self.group = squad_sim.country_group(country)
        self.label = country_display_name(country)
        self.plan = plan
        self.conn = memory_db()
        self.rows = planned_file_rows(country, plan)
        self.row_pids = load_memory_game_data(self.conn, country, self.rows) or {}
        self.unresolved = []
        self.probe_as = ""
        self.aliases = load_aliases(country)
        self.file_ids, self.file_by_pos = self._file_index()
        self.lists = {}
        self.ratings = {}
        self.planned = []
        self.planned_ids = set()
        self.changes = 0
        self.rounds = 0
        self.queue = []
        self.seen = set()
        self.incomplete = []
        self.relinked = []
        self.lineup = lineup.latest_lineup(country, quiet=True, reuse_pinned=True)
        self.recent_alts = {}
        if self.lineup:
            profiles, keyed = self._recent_profiles()
            self.recent_alts = lineup.alt_names(country, list(profiles), keyed)
        self.sim = self.simulate()
        self.foreign = self._foreign_cards()

    def _recent_profiles(self):
        profiles, keyed = {}, {}
        entries = [(r["name"], r["position"], split_csv(r["proficient_positions"]),
                    split_csv(r["semiproficient_positions"]), self.row_pids.get(n)) for n, r in self.rows]
        entries += [(p["tm_name"], p["pos"], p["prof"], p["semi"], p["tm_id"]) for p in self.planned]
        for name, pos, prof, semi, pid in entries:
            key = normalize_name(name)
            profile = profiles.setdefault(key, {"name": name, "roles": set()})
            profile["roles"] |= lineup.row_profile(name, [pos, *prof, *semi])["roles"]
            if pid:
                keyed.setdefault(key, set()).add(str(pid))
        return profiles, keyed

    def _foreign_cards(self):
        if not self.lineup:
            return []
        profiles, _keyed = self._recent_profiles()
        unmatched = lineup.match_recent(profiles, self.lineup, self.recent_alts)["unmatched"]
        names = {a for p in unmatched for a in [lineup.espn_name(p), *p["aliases"]]
                 if len(a.split()) >= 2 and all(len(w.strip(".")) > 1 and not w.endswith(".") for w in a.split())}
        return [{**c, "foreign": True} for c in cardfetch.cards_named(names, self.country)]

    def recent_for(self, pid, card, tm_name, prof, semi, numbers=()):
        mine = [p for p in self.planned if p["tm_id"] == pid]
        same = [bool(r["recent"]) for n, r in self.rows if self.row_pids.get(n) == pid]
        same += [p["recent"] for p in mine]
        if same:
            return any(same), next((p["seed"] for p in mine if p.get("seed")), None)
        if not self.lineup:
            return False, None
        profiles, keyed = self._recent_profiles()
        key = normalize_name(tm_name)
        profile = profiles.setdefault(key, {"name": tm_name, "roles": set()})
        profile["roles"] |= lineup.row_profile(tm_name, [card["pos"], *prof, *semi])["roles"]
        keyed.setdefault(key, set()).add(str(pid))
        mine = lineup.alt_names(self.country, [key], keyed, extra={key: [card["name"]]})
        self.recent_alts[key] = self.recent_alts.get(key, set()) | mine[key]
        confirm = lineup.evidence(self.country, keyed, {key: [int(n) for n in numbers if str(n).isdigit()]})
        result = lineup.match_recent(profiles, self.lineup, self.recent_alts, confirm)
        return bool(result["flags"].get(key)), result["numbers"].get(key)

    def _file_index(self):
        cache = load_card_cache()
        ids = {str(a[k]) for a in self.plan for k in ("old_id", "new_id") if a.get(k)}
        by_line = {a["line"]: a for a in self.plan}
        by_pos = {}
        self.row_card = {}
        for n, r in self.rows:
            hit = cache.get(card_key(self.country, r["name"], r["position"], r["card_type"], r["rating"]))
            if hit and hit.get("id"):
                ids.add(str(hit["id"]))
            a = by_line.get(n) or {}
            if r["card_type"] == "Standard":
                linked = a.get("old_id") if a.get("action") == "unresolved" else a.get("new_id") or a.get("old_id")
                linked = linked or (hit or {}).get("id")
                if linked and (hit or {}).get("type", "Standard") == "Standard":
                    self.row_card[n] = str(linked)
            by_pos.setdefault(r["position"], []).append(r)
        return ids, by_pos

    def simulate(self):
        return squad_sim.simulate(self.conn, self.country, group=self.group)

    def baseline(self):
        folder = os.path.dirname(resolve_players_file(self.country))
        with open(os.path.join(folder, f"{self.country}.txt"), encoding="utf-8") as fh:
            text = fh.read()
        rows = squad_sim.load_players_rows(self.country)
        base = parse_squad_text(text, rows, country=self.country, group=self.group, strict=False)
        cache = load_card_cache()
        for sq in base["squads"]:
            occs = [s["occupant"] for s in sq["starters"] + (sq["substitutes"] or [])] + (sq["wildcards"] or [])
            for occ in occs:
                if occ and not occ["card_type"]:
                    same = self._same_card_row(occ)
                    if same:
                        occ["card_type"], occ["recent"] = "Standard", bool(same["recent"])
                        if self.verbose:
                            self.out(f"  {'baseline':<10} {occ['name']} ({occ['position']} {occ['rating']:.2f}) is "
                                     f"the players-file row {same['name']} ({same['position']} Standard), by player id")
                        continue
                    occ["card_type"], how = self._guess_type(occ, cache)
                    self.out(f"  {'baseline':<10} {occ['name']} ({occ['position']} {occ['rating']:.2f}) is not in "
                             f"the players file; card type {occ['card_type']} ({how})")
        return base

    def _same_card_row(self, occ):
        name_map, ambiguous = load_player_id_map(self.conn)
        try:
            pid = str(resolve_row_id(self.conn, self.country, {"name": occ["name"],
                                               "position": occ["position"]}, name_map, ambiguous, 0))
        except ValueError:
            return None
        hits = [r for n, r in self.rows if r["card_type"] == "Standard" and self.row_pids.get(n) == pid]
        return hits[0] if len(hits) == 1 else None

    def _guess_type(self, occ, cache):
        prefix = f"{self.country}|{_norm(occ['name'])}|{occ['position']}|"
        level = str(int(occ["rating"]))
        groups = {k.split("|")[3] for k in cache
                  if k.startswith(prefix) and k.split("|")[4] in ("", level)}
        if len(groups) == 1:
            group = groups.pop()
            return ("Epic" if group == "EpicBigTime" else group), "from card_cache.json"
        return "Epic", "unknown, ranked as non-Standard"

    def row_pid(self, r):
        return next((self.row_pids.get(n) for n, x in self.rows
                     if x["name"] == r["name"] and x["position"] == r["position"]), None)

    def row_is_card(self, r, pid, card):
        q = self.aliases.get(_norm(r["name"]), r["name"])
        if not (cardfetch.name_score(q, card["name"]) >= 2 or cardfetch.loose_score(q, card["name"]) == 3):
            return False
        if len(cardfetch.norm(q).split()) >= len(cardfetch.norm(card["name"]).split()):
            return True
        tm = (standard_numbers.club_entry(pid) if pid else None) or {}
        names = [n for n in (tm.get("name"), tm.get("full_name")) if n and len(cardfetch.norm(n).split()) > 1]
        return any(cardfetch.name_score(n, card["name"]) >= 2
                   or cardfetch.loose_score(n, card["name"]) == 3 for n in names)

    def in_file(self, card):
        if card["id"] in self.file_ids:
            return f"card #{card['id']} already linked to a players-file row"
        for r in self.file_by_pos.get(card["pos"], []):
            if self.row_is_card(r, self.row_pid(r), card):
                return f"players file has {r['name']} ({r['position']} {r['card_type']} {r['rating']:.2f})"
        return None

    def cards_at(self, positions):
        everywhere = positions == [None]
        want = list(cardfetch.POSITIONS) if everywhere else list(positions)
        for pos in want:
            if pos not in self.lists:
                self.lists[pos] = cardfetch.cached_standard_cards(self.country, pos)
        if all(self.lists[pos] is not None for pos in want):
            cards = sorted((c for pos in want for c in self.lists[pos]), key=lambda c: -c["ovr"])
        else:
            cards = cardfetch.ranked_cards(self.country, None if everywhere else want,
                                           label="all positions" if everywhere else "/".join(want))
        known = cardfetch.known_cards(self.country, want)
        foreign = [c for c in self.foreign if c["pos"] in want]
        return current_iter(self.country, heapq.merge(cards, known, foreign, key=lambda c: -c["ovr"]), want)

    def efhub_entry(self, card):
        cid = (str(card["id"]), card.get("pos"), card["ovr"])
        if cid not in self.ratings:
            self.ratings[cid] = efhub_entry(card)
        e = self.ratings[cid]
        card["pos"] = main_position(e["prof"], card.get("pos"))
        self.ratings[(str(card["id"]), card["pos"], card["ovr"])] = e
        return float(e["rating"]), list(e["prof"]), list(e["semi"])

    def efhub_skip(self, card, exc):
        if not isinstance(exc, efhub.DataOnly):
            self.log(card, "!", "skipped", f"efHUB error: {exc}")
            return
        shown = self.__dict__.setdefault("data_only_seen", set())
        if card["id"] not in shown:
            shown.add(card["id"])
            self.log(card, "-", "skipped", str(exc))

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

    def same_person(self, card):
        hit = standard_numbers.load_entry(card["id"]) or {}
        tm_id = str(hit["tm_id"]) if hit.get("tm_id") and hit.get("nation") == self.country else None
        known = set(self.row_pids.values()) | {p["tm_id"] for p in self.planned}
        if tm_id and tm_id in known:
            return tm_id, f"same player as Transfermarkt {tm_id} in the players file"
        if tm_id:
            return None, None
        for (n, r) in self.rows:
            pid = self.row_pids.get(n)
            if pid and self.row_is_card(r, pid, card):
                return pid, f"players file has {r['name']} ({r['position']} {r['card_type']})"
        return None, None

    def multi_squad(self):
        return len(self.sim["squads"]) > 1

    def _row_index(self, n):
        return next(i for i, (m, _r) in enumerate(self.rows) if m == n)

    def standard_rows(self):
        return [(n, r) for n, r in self.rows if r["card_type"] == "Standard"]

    def identity(self, card, pid):
        try:
            tm = tm_club(self.country, pid)
        except standard_numbers.ClubLookupFailed:
            tm = None
        return standard_numbers.judge(card, known_club(card) or "", pid, tm, record=False)

    def _pick_row(self, card, found):
        same_pos = [x for x in found if x[1]["position"] == card["pos"]]
        if same_pos:
            return same_pos[0]
        if self.multi_squad():
            return None
        return found[0]

    def owner(self, card):
        for n, r in self.standard_rows():
            if self.row_card.get(n) == str(card["id"]):
                return n, r, "same card"
        hit = standard_numbers.load_entry(card["id"]) or {}
        tm_id = str(hit["tm_id"]) if hit.get("tm_id") and hit.get("nation") == self.country else None
        if tm_id:
            return self.owner_by_pid(card, tm_id)
        named = []
        for n, r in self.standard_rows():
            pid = self.row_pids.get(n)
            if pid and self.row_is_card(r, pid, card):
                named.append((n, r, pid))
        if self.multi_squad():
            named = [x for x in named if x[1]["position"] == card["pos"]]
        found = []
        for n, r, pid in named:
            j = self.identity(card, pid)
            if j["ok"]:
                found.append((n, r, f"same player as Transfermarkt {pid}: {j['ev']}"))
            elif self.verbose:
                self.log(card, "-", "not the same player as", f"{r['name']} ({r['position']}): {j['ev']}")
        return self._pick_row(card, found) if found else None

    def owner_by_pid(self, card, pid):
        found = [(n, r, f"same player as Transfermarkt {pid}") for n, r in self.standard_rows()
                 if self.row_pids.get(n) == str(pid)]
        return self._pick_row(card, found) if found else None

    def owned(self, card, own, t):
        n, r, how = own
        linked = self.row_card.get(n)
        if how == "same card":
            if r["position"] == card["pos"]:
                return "skip"
            return self.relink(n, card, t, f"card #{card['id']} is now a Standard {card['pos']} card (position "
                                           f"changed in an update)", forced=True)
        try:
            rating, _prof, _semi = self.efhub_entry(card)
        except efhub.Blocked:
            raise
        except efhub.EfhubError as exc:
            self.efhub_skip(card, exc)
            return "skip"
        card["_rating"] = rating
        if round(rating, 2) <= round(float(r["rating"]), 2):
            self.log(card, "-", "skipped", f"lower-rated Standard card of {r['name']} ({r['position']} "
                     f"{float(r['rating']):.2f}{' #' + linked if linked else ''}); {how}")
            return "skip"
        return self.relink(n, card, t, f"higher-rated Standard card of the same player ({how})")

    def relink(self, n, card, t, why, forced=False):
        try:
            rating, prof, semi = self.efhub_entry(card)
        except efhub.Blocked:
            raise
        except efhub.EfhubError as exc:
            self.efhub_skip(card, exc)
            return "skip"
        card["_rating"] = rating
        card["pos"] = main_position(prof, card["pos"])
        i = self._row_index(n)
        r = self.rows[i][1]
        pid = self.row_pids[n]
        c = self.conn
        if card["pos"] != r["position"] and c.execute(
                "SELECT 1 FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
                (self.country, pid, card["pos"])).fetchone():
            self.log(card, "-", "skipped", f"{r['name']} already has a {card['pos']} row in the players file")
            return "skip"
        relink_sql = ("UPDATE game_data SET position = ?, rating = ?, proficient_positions = ?, "
                      "semiproficient_positions = ? WHERE country = ? AND player_id = ? AND position = ?",
                      (card["pos"], rating, ",".join(prof), ",".join(semi), self.country, pid, r["position"]))
        if not forced:
            c.execute("SAVEPOINT relink_probe")
            try:
                c.execute(*relink_sql)
                trial = self.simulate()
            finally:
                c.execute("ROLLBACK TO relink_probe")
                c.execute("RELEASE relink_probe")
            hurt = compare.worse_slots(self.sim, trial)
            if hurt:
                self.log(card, "-", "skipped", f"keeping {r['name']}'s {r['position']} "
                         f"{float(r['rating']):.2f} card: relinking would make "
                         + "; ".join(f"{w['squad']} {w['section']} {w['slot']} worse ({w['reason']})" for w in hurt))
                return "kept"
        c.execute("BEGIN")
        c.execute(*relink_sql)
        c.execute("COMMIT")
        old_id = self.row_card.get(n)
        a = next(x for x in self.plan if x["line"] == n)
        moved_lists = a.get("new_prof") is not None
        orig = {**r, "proficient_positions": ",".join(a["old_prof"]) if moved_lists else r["proficient_positions"],
                "semiproficient_positions": ",".join(a["old_semi"]) if moved_lists else r["semiproficient_positions"]}
        a.pop("brief", None)
        for k in ("new_prof", "new_semi", "old_prof", "old_semi", "new_pos"):
            a.pop(k, None)
        a.update(action="relink", old_id=old_id, new_id=str(card["id"]), ovr=card["ovr"],
                 max=card.get("max", card["ovr"]), type=card.get("type", "Standard"), new_rating=round(rating, 2),
                 seed=True, reason=f"{why}; found while searching {t['squad']} {t['section']} {t['slot']}")
        if card["pos"] != a["pos"]:
            a["new_pos"] = card["pos"]
        a.update(positions_change(orig, {"prof": prof, "semi": semi}))
        new_row = {**r, "position": card["pos"], "rating": round(rating, 2),
                   "proficient_positions": ",".join(prof), "semiproficient_positions": ",".join(semi)}
        self.rows[i] = (n, new_row)
        self.file_by_pos[r["position"]] = [x for x in self.file_by_pos.get(r["position"], []) if x is not r]
        self.file_by_pos.setdefault(card["pos"], []).append(new_row)
        self.file_ids.add(str(card["id"]))
        self.row_card[n] = str(card["id"])
        self.relinked.append(a)
        self.changes += 1
        before = self.sim
        self.sim = self.simulate()
        places = placements(self.sim, pid, card["pos"])
        self.say(f"{relink_text(a)}; lands {describe_places(self.sim, places)}")
        for w in compare.worse_slots(before, self.sim):
            self.enqueue(make_target(w, before, f"knock-on of relinking {r['name']} #{card['id']}"))
        return "made" if verdict(t, places) == "made" else "relinked"

    def probe(self, card, rating, prof, semi):
        real, why = self.same_person(card)
        self.probe_as = f"probed as {real}: {why}" if real else ""
        pid = real or f"fill-{card['id']}"
        c = self.conn
        c.execute("SAVEPOINT probe")
        try:
            if not real:
                c.execute("INSERT OR REPLACE INTO players (player_id, name) VALUES (?, ?)", (pid, card["name"]))
                c.execute("DELETE FROM jersey WHERE player_id = ?", (pid,))
                c.execute("INSERT INTO jersey (player_id, idx, season, country, number) VALUES (?, 0, NULL, ?, ?)",
                          (pid, self.label, self.free_number()))
            self._insert_card(pid, card, rating, prof, semi)
            sim = self.simulate()
        finally:
            c.execute("ROLLBACK TO probe")
            c.execute("RELEASE probe")
        return sim, placements(sim, pid, card["pos"])

    def numbers(self, card):
        nums = standard_numbers.cached_result(self.country, card)
        if nums is None:
            nums = standard_numbers.check_cards_sync(self.country, [card])[str(card["id"])]
        if nums.get("status") not in (standard_numbers.NUMBERS, standard_numbers.NO_NUMBERS):
            self.__dict__.setdefault("unresolved", [])
            if not any(c["id"] == card["id"] for c, _w in self.unresolved):
                self.unresolved.append((dict(card), nums.get("note") or nums.get("status") or "no result"))
        return nums

    def add(self, card, rating, prof, semi, nums, outcome, t):
        card = {**card, "pos": main_position(prof, card["pos"])}
        pid = str(nums["tm_id"])
        if self.conn.execute("SELECT 1 FROM game_data WHERE country = ? AND player_id = ? AND position = ? "
                             "AND card_type != 'Standard'", (self.country, pid, card["pos"])).fetchone():
            return None
        clash = [p for p in self.conn.execute(
            "SELECT position FROM game_data WHERE country = ? AND player_id = ? AND card_type = 'Standard'",
            (self.country, pid)).fetchall() if p[0] == card["pos"] or not self.multi_squad()]
        if clash:
            mine = [p for p in self.planned if p["tm_id"] == pid and p["pos"] in {x[0] for x in clash}]
            if len(mine) != len(clash) or round(rating, 2) <= max(p["rating"] for p in mine):
                return None
            for p in mine:
                self.conn.execute("DELETE FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
                                  (self.country, pid, p["pos"]))
                self.planned.remove(p)
                self.say(f"replacing planned {p['tm_name']} ({p['pos']} {p['rating']:.2f}) #{p['card_id']} with "
                          f"higher-rated Standard card #{card['id']} ({card['pos']} {rating:.2f})")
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
        renamed = False
        owner = self.name_owner(tm_name, card["pos"], pid)
        if owner and owner != pid:
            new, notes = pick_new_name(self.country, pid, card, card["pos"], [tm_name])
            if not new:
                c.execute("BEGIN")
                c.execute("DELETE FROM game_data WHERE country = ? AND player_id = ? AND position = ?",
                          (self.country, pid, card["pos"]))
                c.execute("COMMIT")
                self.note(f"! unresolved {card['name']} #{card['id']}: name '{tm_name}' maps to pes.db player "
                          f"{owner}, not Transfermarkt {pid}, and no free name ({'; '.join(notes)})")
                return None
            self.note(f"name {card['name']} #{card['id']}: '{tm_name}' maps to pes.db player {owner}; "
                      f"using '{new}' (Transfermarkt {pid})")
            tm_name = new
            renamed = True
            c.execute("UPDATE players SET name = ? WHERE player_id = ?", (new, pid))
        recent, seed = self.recent_for(pid, card, tm_name, prof, semi, nums.get("numbers") or ())
        if recent:
            c.execute("UPDATE game_data SET recent = 1 WHERE country = ? AND player_id = ? AND position = ?",
                      (self.country, pid, card["pos"]))
        if seed:
            seed_jersey(c, pid, seed, country_display_name(self.country), tm_name)
        before = self.sim
        self.sim = self.simulate()
        places = placements(self.sim, pid, card["pos"])
        self.planned.append({
            "name": card["name"], "tm_name": tm_name, "tm_id": pid, "pos": card["pos"],
            "rating": round(rating, 2), "recent": recent, "seed": seed, "card_id": card["id"], "ovr": card["ovr"],
            "max": card.get("max", card["ovr"]), "type": card.get("type", "Standard"),
            "prof": prof, "semi": semi, "numbers": nums["numbers"], "outcome": outcome,
            "target": f"{t['squad']} {t['section']} {t['slot']}", "where": describe_places(self.sim, places),
            "db_name": tm_name if renamed else None,
        })
        self.planned_ids.add(card["id"])
        self.changes += 1
        for w in compare.worse_slots(before, self.sim):
            self.enqueue(make_target(w, before, f"knock-on of {card['name']} #{card['id']}"))
        return places

    def name_owner(self, name, pos, pid):
        override = fetch_game_data.get_manual_override(self.country, name, position=pos)
        if override:
            return str(override)
        key = fetch_game_data.normalize_name(name)
        rows = self.conn.execute("SELECT player_id, name FROM players").fetchall()
        others = sorted({str(p) for p, n in rows if fetch_game_data.normalize_name(n) == key} - {pid})
        return ", ".join(others) or None

    def enqueue(self, t, front=False):
        k = target_key(t)
        if k in self.seen:
            return
        self.seen.add(k)
        if front:
            self.queue.insert(0, t)
        else:
            self.queue.append(t)

    def say(self, text):
        if self.header:
            self.out(self.header)
            self.header = None
        self.out(f"  {'':<10} {text}")

    def note(self, text):
        if self.verbose:
            self.say(text)

    def log(self, card, mark, what, detail="", extra=""):
        if card.get("_rating") is not None:
            label = f"{card['pos']} {card['_rating']:.2f}"
        else:
            label = f"{card['pos']} OVR {card['ovr']}"
        text = f"{mark} {card['name']} ({label}) #{card['id']} {what}"
        if detail:
            text += f", {detail}"
        if extra and self.verbose:
            text += f"; {extra}"
        if mark == "-":
            self.note(text)
        else:
            self.say(text)

    def tiers(self, t):
        positions = target_positions(t)
        if t["section"] == "wildcard":
            return [("main", positions)]
        kinds = TIERS if t["section"] == "substitutes" else TIERS[:2]
        if positions == ["GK"] and not self.outfield_gk_familiarity:
            kinds = ("main",)
        out = [(k, positions) for k in kinds]
        if t["section"] == "substitutes" and t["slot"] in SUB_WING_SLOTS:
            out.insert(1, ("main", ["SS"]))
        return out

    @cached_property
    def outfield_gk_familiarity(self):
        return outfield_gk_familiarity(self.conn)

    def tier_cards(self, kind, positions):
        if kind == "main":
            return self.cards_at(positions)
        others = [p for p in cardfetch.POSITIONS if p not in positions]
        level, what = (2, "proficient") if kind == "proficient" else (1, "semi-proficient or better")
        iters = [current_iter(self.country, cardfetch.ranked_cards(self.country, others, plays=(slot, level),
                                                                    label=f"other positions {what} at {slot}"),
                              others)
                 for slot in positions]
        return iters[0] if len(iters) == 1 else merge_by_ovr(iters)

    def known_positions(self, card):
        cid = str(card["id"])
        e = self.ratings.get((cid, card.get("pos"), card["ovr"]))
        if e is None:
            e = efhub.load_cache().get(str(int(cid)))
            if efhub._entry_due(e, card["ovr"], date.today(), card.get("pos")):
                return None
        if not (isinstance(e.get("prof"), list) and isinstance(e.get("semi"), list)):
            return None
        return list(e["prof"]), list(e["semi"])

    def run_target(self, t):
        self.header = f"  {'search':<10} {describe_target(t) if self.verbose else short_target(t)}"
        if self.verbose:
            self.out(self.header)
            self.header = None
        done = "resolved: slot already upgraded by earlier additions" if t.get("upgrade") else \
            "resolved: no longer worse after earlier additions"
        if not still_open(t, self.sim):
            self.note(done)
            return
        special = special_wildcard(t, self.sim)
        if special:
            self.note(f"skipped: the wildcard is now {short_occupant(special)}, a {special['card_type']} card no "
                      f"Standard card can outrate")
            return
        for i, (kind, positions) in enumerate(self.tiers(t)):
            if i and not still_open(t, self.sim):
                self.note(done)
                return
            result = self.walk(t, kind, positions)
            if result == "resolved":
                return
            if result:
                self.same_whole_number(*result, t, kind, positions)
                return
        self.note("every tier walked; slot left as it is")

    def walk(self, t, kind, positions):
        slots = list(positions)
        scope = "all positions" if positions == [None] else "/".join(positions)
        slot = scope
        cands = self.tier_cards(kind, positions)
        tier = f"tier {TIER_NAMES[kind]} {scope}"
        self.note(f"{tier}: walking by OVR" + ("" if kind == "main" else
                  f" through other main positions that pesdb lists as playing {slot}"))
        skipped_in_file = []
        not_listed = 0
        looked = 0
        result = None
        for card in cands:
            looked += 1
            card = dict(card)
            if card["id"] in self.planned_ids:
                continue
            if cached_data_only(card):
                self.efhub_skip(card, efhub.DataOnly(data_only_text(card)))
                continue
            if kind != "main":
                known = self.known_positions(card)
                if known and not in_tier(kind, slots, *known):
                    not_listed += 1
                    continue
            seen = self.__dict__.setdefault("owner_seen", {})
            if card["id"] in seen:
                skipped_in_file.append(f"{card['name']} #{card['id']} ({seen[card['id']]})")
                continue
            own = self.owner(card)
            if own:
                done = self.owned(card, own, t)
                if done == "made":
                    result = (card, card["_rating"])
                    break
                if done == "kept":
                    seen[card["id"]] = (f"{own[1]['name']} keeps the {own[1]['position']} card, which "
                                        f"serves the squad better")
                if done == "skip":
                    seen[card["id"]] = (f"card #{card['id']} already linked to {own[1]['name']} "
                                        f"({own[1]['position']})" if own[2] == "same card"
                                        else f"not the highest-rated Standard card of {own[1]['name']}")
                    if own[2] == "same card":
                        skipped_in_file.append(f"{card['name']} #{card['id']} ({seen[card['id']]})")
                if done == "relinked" and not still_open(t, self.sim):
                    self.note("resolved: no longer worse after the relink")
                    result = "resolved"
                    break
                continue
            why = self.in_file(card)
            if why:
                skipped_in_file.append(f"{card['name']} #{card['id']} ({why})")
                continue
            best = card["ovr"] + 0.99
            sim, places = self.probe(card, best, *best_case(kind, card, slots))
            best_verdict = verdict(t, places)
            if best_verdict != "made" and self.probe_as:
                self.log(card, "-", "skipped", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)}: "
                         f"{describe_places(sim, places)}; {self.probe_as}, the drafter keeps one card per player")
                continue
            if best_verdict == "out":
                self.log(card, "-", "pre-screen stop", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)}"
                         f" + unique number: {describe_places(sim, places)}", "lower OVR cannot do better")
                break
            best_where = describe_places(sim, places)
            try:
                rating, prof, semi = self.efhub_entry(card)
            except efhub.Blocked:
                raise
            except efhub.EfhubError as exc:
                self.efhub_skip(card, exc)
                continue
            card["_rating"] = rating
            if not in_tier(kind, slots, prof, semi):
                if self.verbose:
                    self.log(card, "-", f"skipped not {TIER_NAMES[kind]}", f"efHUB positions "
                             f"{efhub.format_positions(prof)}, {efhub.format_positions(semi)}")
                continue
            sim, places = self.probe(card, rating, prof, semi)
            if verdict(t, places) != "made":
                if best_verdict == "elsewhere":
                    self.log(card, "-", "skipped", f"best case {best:.2f}{TIER_CASE[kind].format(slot=slot)} "
                             f"lands {best_where}; exact rating + unique number: {describe_places(sim, places)}",
                             "that slot gets its own search")
                    continue
                if not places:
                    self.log(card, "-", "skipped", "exact rating + unique number: not selected")
                    continue
                exact = describe_places(sim, places)
                hit = self.bonus_add(card, rating, prof, semi, exact,
                                     f"best case reaches the target; exact rating lands {exact}", t)
                if hit == "made":
                    result = (card, rating)
                    break
                if hit == "resolved":
                    self.note("resolved: no longer worse after the bonus card")
                    result = "resolved"
                    break
                continue
            nums = self.numbers(card)
            if nums.get("transient"):
                self.log(card, "!", "skipped", f"{nums['note']}; target kept pending")
                self.incomplete.append(t)
                continue
            if not nums["usable"]:
                self.log(card, "-", "skipped", no_numbers_text(nums))
                continue
            own = self.owner_by_pid(card, nums["tm_id"])
            if own:
                done = self.owned(card, own, t)
                if done == "made":
                    result = (card, rating)
                    break
                continue
            places = self.add(card, rating, prof, semi, nums, "tried", t)
            if places is None:
                self.log(card, "-", "skipped", f"Transfermarkt id {nums['tm_id']} already has a Standard row "
                         f"rated the same or higher (or a {card['pos']} row) in the players file or this run")
                continue
            if landed(t, places, self.sim):
                self.planned[-1]["outcome"] = "made it"
                self.log(card, "+", "added (made it)",
                         f"numbers {numbers_text(nums)}; lands {describe_places(self.sim, places)}")
                result = (card, rating)
                break
            if verdict(t, places) == "made":
                self.planned[-1]["outcome"] = "made it"
                self.log(card, "+", "added (made it)",
                         f"numbers {numbers_text(nums)}; lands {describe_places(self.sim, places)}; "
                         f"{t['section']} {t['slot']} itself is still open, walk continues")
                continue
            self.log(card, "+", "added (tried)", f"numbers {numbers_text(nums)}; with real numbers: "
                     f"{describe_places(self.sim, places)}")
            if not still_open(t, self.sim):
                self.note("resolved: no longer open after this addition")
                result = "resolved"
                break
        else:
            if self.verbose:
                self.note(f"{tier}: candidates exhausted")
        if self.verbose and skipped_in_file:
            self.note(f"already in players file: {len(skipped_in_file)} (" + "; ".join(skipped_in_file) + ")")
        if self.verbose and not_listed:
            self.note(f"not listing {slot} as {TIER_NAMES[kind]} (efHUB positions already known): {not_listed}")
        if self.verbose:
            self.note(f"{tier}: looked at {looked} card(s)")
        return result

    def bonus_add(self, card, rating, prof, semi, exact, why, t):
        nums = self.numbers(card)
        if nums.get("transient"):
            self.log(card, "!", "skipped (bonus)", f"{nums['note']}; target kept pending",
                     f"exact rating lands {exact}")
            self.incomplete.append(t)
            return None
        if not nums["usable"]:
            self.log(card, "-", "skipped (bonus)", no_numbers_text(nums), f"exact rating lands {exact}")
            return None
        reason = f"bonus while searching {t['squad']} {t['section']} {t['slot']}: {why}"
        places = self.add(card, rating, prof, semi, nums, "bonus", t)
        if places is None:
            self.log(card, "-", "skipped (bonus)", f"Transfermarkt id {nums['tm_id']} already has a "
                     f"{card['pos']} row in the players file")
            return None
        p = self.planned[-1]
        p["target"] = reason
        where = describe_places(self.sim, places)
        if verdict(t, places) == "made":
            p["outcome"] = "made it"
            self.log(card, "+", "added (made it)", f"numbers {numbers_text(nums)}; lands {where}", why)
            return "made" if landed(t, places, self.sim) else None
        if not places:
            p["outcome"] = "tried (bonus)"
            self.log(card, "+", "added (tried as bonus)", f"numbers {numbers_text(nums)}; with real numbers: "
                     f"not selected", why)
        else:
            self.log(card, "+", "added (bonus)", f"numbers {numbers_text(nums)}; lands {where}", why)
        if not still_open(t, self.sim):
            return "resolved"
        return None

    def same_whole_number(self, card, rating, t, kind="main", positions=None):
        level = math.floor(round(rating, 2))
        slots = list(positions or [card["pos"]])
        pool = self.cards_at(slots) if kind == "main" else self.tier_cards(kind, positions)
        for c in pool:
            c = dict(c)
            if c["ovr"] < level - 1:
                break
            if c["id"] in self.planned_ids or abs(c["ovr"] - level) > 1 or self.in_file(c) or cached_data_only(c):
                continue
            if kind != "main":
                known = self.known_positions(c)
                if known and not in_tier(kind, slots, *known):
                    continue
            try:
                r, prof, semi = self.efhub_entry(c)
            except efhub.Blocked:
                raise
            except efhub.DataOnly as exc:
                self.efhub_skip(c, exc)
                continue
            except efhub.EfhubError as exc:
                self.log(c, "!", "skipped (same whole number)", f"efHUB error: {exc}")
                continue
            c["_rating"] = r
            if math.floor(round(r, 2)) != level or not in_tier(kind, slots, prof, semi):
                continue
            nums = self.numbers(c)
            if nums.get("transient"):
                self.log(c, "!", "skipped (same whole number)", f"{nums['note']}; target kept pending")
                self.incomplete.append(t)
                continue
            if not nums["usable"]:
                self.log(c, "-", "skipped (same whole number)", no_numbers_text(nums))
                continue
            places = self.add(c, r, prof, semi, nums, "same whole number", t)
            if places is None:
                self.log(c, "-", "skipped (same whole number)", f"Transfermarkt id {nums['tm_id']} already in file")
                continue
            self.log(c, "+", "added (same whole number)",
                     f"numbers {numbers_text(nums)}; lands {describe_places(self.sim, places)}")

    def run(self):
        pending = load_pending().get(self.country, {})
        for t in pending.get("targets", []):
            t = {k: v for k, v in t.items() if k != "dry_run"}
            t["origin"] = f"pending since {pending.get('t', '?')}"
            self.enqueue(t)
        base = self.baseline()
        worse = compare.worse_slots(base, self.sim)
        resumed = len(self.queue)
        for w in worse:
            self.enqueue(make_target(w, base, "baseline"))
        before = len(self.queue)
        for t in upgrade_targets(self.sim, [t for t in self.queue if not t.get("upgrade")]):
            self.enqueue(t)
        ups = len(self.queue) - before
        if self.queue or self.verbose:
            self.out(f"  {'search':<10} {len(worse)} slot(s) worse than {self.country}.txt, {ups} upgrade target(s)"
                     + (f", {resumed} pending target(s) resumed" if pending else ""))
        if self.foreign and self.queue:
            listed = ", ".join(f"{c['name']} ({c['pos']} {c['ovr']}, {(c.get('nation') or '?').title()}) #{c['id']}"
                               for c in self.foreign)
            self.out(f"  {'search':<10} squad players with a Standard card of another nationality: {listed}")
        stopped = self.drop_targets_without_cards() or self.settle(base)
        left = self.queue + [t for t in self.incomplete if t not in self.queue]
        self.update_pending(left, pending)
        if stopped:
            self.out(f"  {'search':<10} ! stopped: {stopped}; {len(left)} target(s) saved to standard_pending")
        return {"worse": worse, "planned": self.planned, "stopped": stopped, "pending": left,
                "unresolved": self.unresolved, "relinked": self.relinked}

    def drop_targets_without_cards(self):
        if not self.queue or self.foreign or any(s["occupant"] for sq in self.sim["squads"]
                                                 for s in sq["starters"] + (sq["substitutes"] or [])):
            return None
        try:
            if next(cardfetch.ranked_cards(self.country), None) is not None:
                return None
        except INTERRUPTS as exc:
            return f"{type(exc).__module__}.{type(exc).__name__}: {exc}"
        self.out(f"  {'search':<10} no Standard cards on pesdb for {self.country}")
        self.queue.clear()
        return None

    def settle(self, base):
        self.rounds = 1
        while True:
            changes_before = self.changes
            stopped = self.drain_queue()
            if stopped or self.changes == changes_before:
                return stopped
            self.queue_round_targets(base, f"round {self.rounds + 1}")
            if not self.queue:
                return None
            self.rounds += 1
            self.out(f"  {'search':<10} round {self.rounds}: {len(self.queue)} slot(s) changed by earlier additions")

    def drain_queue(self):
        while self.queue:
            try:
                self.run_target(self.queue[0])
            except INTERRUPTS as exc:
                return f"{type(exc).__module__}.{type(exc).__name__}: {exc}"
            self.queue.pop(0)
        return None

    def queue_round_targets(self, base, origin):
        for w in compare.worse_slots(base, self.sim):
            self.enqueue(make_target(w, base, origin))
        for t in upgrade_targets(self.sim, [t for t in self.queue if not t.get("upgrade")]):
            self.enqueue(t)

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
