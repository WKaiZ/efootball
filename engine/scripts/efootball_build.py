import difflib
import gzip
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, ROOT)

from common import playerfile
from common.files import read_json, read_optional_json, write_json
from common.nations import GROUPS, RESERVE, groups, players_path, squad_path as squad_file
from common.paths import CARD_CACHE_PATH, CARD_NAMES_PATH
from jersey_fetch.names import normalize_name as norm
from jersey_fetch.storage import get_manual_override

import cachedb
import carddetails
import cardfetch
import clubs
import history_files
import imgcache
import reserve_store
import siteclubs
import squad_managers
import tmfetch

REPO_URL = "https://github.com/WKaiZ/efootball"

FOTMOB_IMG = "https://images.fotmob.com/image_resources/playerimages/{id}.png"
TM_LINK = tmfetch.TM_LINK
TM_DAILY_LIMIT = int(os.environ.get("EFOOTBALL_TM_LIMIT") or "23")
TM_NULL_LIMIT = int(os.environ.get("EFOOTBALL_TM_NULL_LIMIT", "3"))
TM_ERROR_LIMIT = int(os.environ.get("EFOOTBALL_TM_ERROR_LIMIT", "5"))
TM_BLOCK_ABORT = int(os.environ.get("EFOOTBALL_TM_BLOCK_ABORT", "3"))
TM_BLOCKED_WAIT = float(os.environ.get("TM_BLOCKED_WAIT", "45"))
TM_BLOCKED_RETRIES = int(os.environ.get("TM_BLOCKED_RETRIES", "2"))

DATA_DIR = os.path.join(ROOT, "data")
SQUADS_PATH = os.path.join(REPO, "docs", "squads.json")
PLAYERS_PATH = os.path.join(REPO, "docs", "players.json")
HISTORY_PATH = os.path.join(REPO, "docs", "history.json")
CACHE_PATH = os.path.join(DATA_DIR, "img_cache.json")
OVERRIDES_PATH = os.path.join(DATA_DIR, "overrides.json")
CARD_LIMIT = int(os.environ.get("EFOOTBALL_CARD_LIMIT") or "150")
CARD_DELAY = float(os.environ.get("EFOOTBALL_CARD_DELAY", "6"))
CARD_TTL_DAYS = int(os.environ.get("EFOOTBALL_CARD_TTL_DAYS", "7"))
CARD_TYPE_FILTER = os.environ.get("EFOOTBALL_CARD_TYPES", "all")
CARD_BLOCK_ABORT = int(os.environ.get("EFOOTBALL_CARD_BLOCK_ABORT", "3"))
CARD_NEWEST_AFTER = os.environ.get("EFOOTBALL_CARD_NEWEST_AFTER", "2026-11-23")

_SCOT = "\U0001F3F4\U000E0067\U000E0062\U000E0073\U000E0063\U000E0074\U000E007F"
_WALES = "\U0001F3F4\U000E0067\U000E0062\U000E0077\U000E006C\U000E0073\U000E007F"
_ENG = "\U0001F3F4\U000E0067\U000E0062\U000E0065\U000E006E\U000E0067\U000E007F"
SUBDIVISION_FLAGS = {"england": _ENG, "scotland": _SCOT, "wales": _WALES}

ISO2 = {
    'afghanistan': 'af',
    'albania': 'al',
    'algeria': 'dz',
    'american-samoa': 'as',
    'andorra': 'ad',
    'angola': 'ao',
    'anguilla': 'ai',
    'antigua-and-barbuda': 'ag',
    'argentina': 'ar',
    'armenia': 'am',
    'aruba': 'aw',
    'australia': 'au',
    'austria': 'at',
    'azerbaijan': 'az',
    'bahamas': 'bs',
    'bahrain': 'bh',
    'bangladesh': 'bd',
    'barbados': 'bb',
    'belarus': 'by',
    'belgium': 'be',
    'belize': 'bz',
    'benin': 'bj',
    'bermuda': 'bm',
    'bhutan': 'bt',
    'bolivia': 'bo',
    'bosnia-and-herzegovina': 'ba',
    'botswana': 'bw',
    'brazil': 'br',
    'british-virgin-islands': 'vg',
    'brunei': 'bn',
    'bulgaria': 'bg',
    'burkina-faso': 'bf',
    'burundi': 'bi',
    'cabo-verde': 'cv',
    'cambodia': 'kh',
    'cameroon': 'cm',
    'canada': 'ca',
    'cayman-islands': 'ky',
    'central-african-republic': 'cf',
    'chad': 'td',
    'chile': 'cl',
    'china-pr': 'cn',
    'chinese-taipei': 'tw',
    'colombia': 'co',
    'comoros': 'km',
    'congo': 'cg',
    'congo-dr': 'cd',
    'cook-islands': 'ck',
    'costa-rica': 'cr',
    'cote-divoire': 'ci',
    'croatia': 'hr',
    'cuba': 'cu',
    'curacao': 'cw',
    'cyprus': 'cy',
    'czechia': 'cz',
    'denmark': 'dk',
    'djibouti': 'dj',
    'dominica': 'dm',
    'dominican-republic': 'do',
    'dpr-korea': 'kp',
    'ecuador': 'ec',
    'egypt': 'eg',
    'el-salvador': 'sv',
    'equatorial-guinea': 'gq',
    'eritrea': 'er',
    'estonia': 'ee',
    'eswatini': 'sz',
    'ethiopia': 'et',
    'faroe-islands': 'fo',
    'fiji': 'fj',
    'finland': 'fi',
    'france': 'fr',
    'gabon': 'ga',
    'gambia': 'gm',
    'georgia': 'ge',
    'germany': 'de',
    'ghana': 'gh',
    'gibraltar': 'gi',
    'greece': 'gr',
    'grenada': 'gd',
    'guam': 'gu',
    'guatemala': 'gt',
    'guinea': 'gn',
    'guinea-bissau': 'gw',
    'guyana': 'gy',
    'haiti': 'ht',
    'honduras': 'hn',
    'hong-kong': 'hk',
    'hungary': 'hu',
    'iceland': 'is',
    'india': 'in',
    'indonesia': 'id',
    'ir-iran': 'ir',
    'iraq': 'iq',
    'israel': 'il',
    'italy': 'it',
    'jamaica': 'jm',
    'japan': 'jp',
    'jordan': 'jo',
    'kazakhstan': 'kz',
    'kenya': 'ke',
    'korea-republic': 'kr',
    'kosovo': 'xk',
    'kuwait': 'kw',
    'kyrgyz-republic': 'kg',
    'laos': 'la',
    'latvia': 'lv',
    'lebanon': 'lb',
    'lesotho': 'ls',
    'liberia': 'lr',
    'libya': 'ly',
    'liechtenstein': 'li',
    'lithuania': 'lt',
    'luxembourg': 'lu',
    'macau-china': 'mo',
    'madagascar': 'mg',
    'malawi': 'mw',
    'malaysia': 'my',
    'maldives': 'mv',
    'mali': 'ml',
    'malta': 'mt',
    'mauritania': 'mr',
    'mauritius': 'mu',
    'mexico': 'mx',
    'moldova': 'md',
    'mongolia': 'mn',
    'montenegro': 'me',
    'montserrat': 'ms',
    'morocco': 'ma',
    'mozambique': 'mz',
    'myanmar': 'mm',
    'namibia': 'na',
    'nepal': 'np',
    'netherlands': 'nl',
    'new-caledonia': 'nc',
    'new-zealand': 'nz',
    'nicaragua': 'ni',
    'niger': 'ne',
    'nigeria': 'ng',
    'north-macedonia': 'mk',
    'northern-ireland': 'gb',
    'norway': 'no',
    'oman': 'om',
    'pakistan': 'pk',
    'palestine': 'ps',
    'panama': 'pa',
    'papua-new-guinea': 'pg',
    'paraguay': 'py',
    'peru': 'pe',
    'philippines': 'ph',
    'poland': 'pl',
    'portugal': 'pt',
    'puerto-rico': 'pr',
    'qatar': 'qa',
    'republic-of-ireland': 'ie',
    'romania': 'ro',
    'russia': 'ru',
    'rwanda': 'rw',
    'samoa': 'ws',
    'san-marino': 'sm',
    'sao-tome-and-principe': 'st',
    'saudi-arabia': 'sa',
    'senegal': 'sn',
    'serbia': 'rs',
    'seychelles': 'sc',
    'sierra-leone': 'sl',
    'singapore': 'sg',
    'slovakia': 'sk',
    'slovenia': 'si',
    'solomon-islands': 'sb',
    'somalia': 'so',
    'south-africa': 'za',
    'south-sudan': 'ss',
    'spain': 'es',
    'sri-lanka': 'lk',
    'st-kitts-and-nevis': 'kn',
    'st-lucia': 'lc',
    'st-vincent-and-grenadines': 'vc',
    'sudan': 'sd',
    'suriname': 'sr',
    'sweden': 'se',
    'switzerland': 'ch',
    'syria': 'sy',
    'tahiti': 'pf',
    'tajikistan': 'tj',
    'tanzania': 'tz',
    'thailand': 'th',
    'timor-leste': 'tl',
    'togo': 'tg',
    'tonga': 'to',
    'trinidad-and-tobago': 'tt',
    'tunisia': 'tn',
    'turkiye': 'tr',
    'turkmenistan': 'tm',
    'turks-and-caicos-islands': 'tc',
    'uganda': 'ug',
    'ukraine': 'ua',
    'united-arab-emirates': 'ae',
    'uruguay': 'uy',
    'us-virgin-islands': 'vi',
    'usa': 'us',
    'uzbekistan': 'uz',
    'vanuatu': 'vu',
    'venezuela': 've',
    'vietnam': 'vn',
    'yemen': 'ye',
    'zambia': 'zm',
    'zimbabwe': 'zw',
}
DISPLAY = {"usa": "USA", "china-pr": "China PR", "congo-dr": "Congo DR",
           "ir-iran": "IR Iran", "republic-of-ireland": "Republic of Ireland",
           "cote-divoire": "Côte d'Ivoire", "korea-republic": "Korea Republic",
           "turkiye": "Türkiye", "united-arab-emirates": "United Arab Emirates",
           "bosnia-and-herzegovina": "Bosnia and Herzegovina", "cabo-verde": "Cabo Verde",
           "curacao": "Curaçao", "gambia": "The Gambia", "dpr-korea": "DPR Korea",
           "congo": "Congo", "singapore": "Singapore", "st-kitts-and-nevis": "St. Kitts and Nevis",
           "st-lucia": "St. Lucia", "st-vincent-and-grenadines": "St. Vincent / Grenadines",
           "sao-tome-and-principe": "São Tomé and Príncipe", "macau-china": "Macau, China",
           "chinese-taipei": "Chinese Taipei", "us-virgin-islands": "US Virgin Islands"}

def flag_for(country):
    if country in SUBDIVISION_FLAGS:
        return SUBDIVISION_FLAGS[country]
    iso = ISO2.get(country)
    if not iso:
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("a")) for c in iso.lower())

def log(*a):
    print(*a, file=sys.stderr, flush=True)

def display_name(country):
    return DISPLAY.get(country, country.replace("-", " ").replace("_", " ").title())

SQUAD_KEYS = ("first", "second", "third", "fourth")

def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True).stdout

def squad_players(rows):
    return [dict(row) for row in rows if row["name"]]

def squad_cards(rows):
    cards = {}
    for p in squad_players(rows):
        cards.setdefault((p["squad"], p["name"], p["pos"], p["number"]), []).append(p["rating"])
    return cards

def pool_key(row):
    return row["name"], row["pos"], row["card"], row["prof"], row["semi"]

def pool_cards(rows):
    cards = {}
    for row in rows:
        cards.setdefault(pool_key(row), []).append(row["rating"])
    return cards

def backfill_card_fixes(pool_texts, pool_now):
    def latest(rows):
        return {(norm(row["name"]), row["pos"]): row for row in rows}

    ref = latest(pool_now or [])
    out, fixed = [], set()
    for d, rows in pool_texts:
        changed = []
        for row in rows:
            newer = ref.get((norm(row["name"]), row["pos"]))
            if newer and newer["card"] != row["card"] and abs(newer["rating"] - row["rating"]) <= 0.025:
                row = {**row, "card": newer["card"]}
                fixed.add(f"{row['name']} {row['pos']}")
            changed.append(row)
        ref.update(latest(changed))
        out.append((d, changed))
    return out, sorted(fixed)

def _names_in(squad, pool):
    return {row["name"] for row in [*(squad or []), *(pool or [])] if row["name"]}

def detect_renames(squad_texts, pool_texts, squad_now, pool_now, today):
    def similar(a, b):
        a, b = norm(a), norm(b)
        whole = difflib.SequenceMatcher(None, a, b).ratio()
        surname = difflib.SequenceMatcher(None, a.split()[-1], b.split()[-1]).ratio()
        return whole if surname >= 0.85 else 0

    days = {}
    for key, texts, now in (("s", squad_texts, squad_now), ("p", pool_texts, pool_now)):
        for d, t in reversed(texts):
            days.setdefault(d, {})[key] = t
        if now is not None:
            days.setdefault(today.isoformat(), {})[key] = now
    cur, prev, renames = {}, None, {}
    for d in sorted(days):
        cur.update(days[d])
        names = _names_in(cur.get("s"), cur.get("p"))
        if prev is not None:
            new = names - prev
            for old in prev - names:
                if not new:
                    break
                best = max(new, key=lambda n: similar(old, n))
                if norm(old) != norm(best) and similar(old, best) >= 0.8:
                    renames[old] = best
        prev = names
    for old in list(renames):
        seen = {old}
        while renames[old] in renames and renames[old] not in seen:
            seen.add(renames[old])
            renames[old] = renames[renames[old]]
    return renames

SPLIT_NAMES = {
    "korea-republic": {("Tae-hyeon Kim", "RB"): "Tae-hyun Kim"},
    "senegal": {("Idrissa Gueye", "DMF"): "Idrissa Gana Gueye"},
}

def split_shared_names(country, rows):
    names = SPLIT_NAMES.get(country, {})
    return [{**row, "name": names.get((row["name"], row["pos"]), row["name"])} for row in rows]

def apply_renames(rows, renames):
    return [{**row, "name": renames.get(row["name"], row["name"])} for row in rows]

def parse_pool(rows):
    pool = {}
    for row in rows:
        entry = pool.setdefault(norm(row["name"]), {"name": row["name"], "recent": row["recent"], "rows": []})
        entry["rows"].append([row["pos"], row["rating"], row["card"], row["prof"], row["semi"], row["recent"]])
    for entry in pool.values():
        entry["rows"].sort(key=lambda r: -r[1])
    return pool

def history_texts(repo, rel_path, related_paths=(), after=None):
    paths_to_check = list(dict.fromkeys((rel_path, *related_paths)))
    revisions = [f"{after}..HEAD"] if after else []
    commits = []
    for rel in paths_to_check:
        out = git(repo, "log", "--follow", "--format=C|%H|%cI", "--name-status",
                  *revisions, "--", rel)
        h = stamp = None
        for ln in out.splitlines():
            if ln.startswith("C|"):
                _, h, stamp = ln.split("|", 2)
            elif ln.strip():
                status, *paths = ln.split("\t")
                if status.startswith("D"):
                    active = set(git(repo, "ls-tree", "-r", "--name-only", h,
                                     "--", *paths_to_check).splitlines())
                    path = next((candidate for candidate in paths_to_check
                                 if candidate in active), None)
                else:
                    path = paths[-1]
                commits.append((h, stamp, path, rel == rel_path))
                if status.startswith("C"):
                    break
    latest = {}
    for h, stamp, path, preferred in commits:
        d = stamp[:10]
        key = (datetime.fromisoformat(stamp), path is not None, preferred)
        if d not in latest or key > latest[d][0]:
            latest[d] = (key, h, path)
    return [(d, git(repo, "show", f"{h}:{path}") if path else "")
            for d, (_, h, path) in sorted(latest.items(), reverse=True)]

def write_history(updated, baseline, histories):
    write_json(HISTORY_PATH, {"updated": updated, "countries": {**baseline, **histories}}, compact=True)

def history_baseline(repo):
    root = git(repo, "log", "--first-parent", "--max-parents=0",
               "--format=%H", "--grep=^eFootball-History-Baseline: 1$").strip()
    if not root:
        return None, {}, {}, {}
    saved = json.loads(git(repo, "show", f"{root}:docs/history.json"))
    squads = json.loads(git(repo, "show", f"{root}:docs/squads.json"))
    with gzip.open(os.path.join(DATA_DIR, "squad_history_baseline.json.gz"), "rt", encoding="utf-8") as f:
        versions = json.load(f)
    return root, saved["countries"], versions, published_cards(squads)

def old_paths(country, suffix):
    return [f"nations/{group}/{country}/{country}{suffix}" for group in GROUPS]

def squad_members(rows):
    members = {}
    for p in squad_players(rows):
        members.setdefault(norm(p["name"]), p)
    return members

def _squad_states(rows):
    states = {}
    for p in squad_players(rows):
        entry = states.setdefault((norm(p["name"]), p["pos"]), [p["name"], []])
        entry[1].append([p["squad"], p["section"], p["slot"], p["number"], p["rating"]])
    return states

def _pool_states(rows):
    return {(key, row[0]): [e["name"], [row[1], row[2], row[5]]]
            for key, e in parse_pool(rows).items() for row in e["rows"]}

def _join_position_changes(hist):
    events = {}
    for (name, pos), snaps in hist.items():
        for i, snap in enumerate(snaps):
            previous = snaps[i - 1] if i else None
            if previous and previous["p"] and not snap["p"] and not snap["a"]:
                events.setdefault((name, snap["d"]), {"out": [], "in": []})["out"].append(
                    (pos, previous["p"][1]))
            if snap["p"] and (previous is None or not previous["p"]):
                events.setdefault((name, snap["d"]), {"out": [], "in": []})["in"].append(
                    (pos, snap["p"][1]))

    for (name, day), changes in sorted(events.items(), key=lambda item: item[0][1]):
        if len(changes["out"]) != 1 or len(changes["in"]) != 1:
            continue
        old_pos, old_type = changes["out"][0]
        new_pos, new_type = changes["in"][0]
        if old_pos == new_pos or old_type != new_type:
            continue
        old_key, new_key = (name, old_pos), (name, new_pos)
        old_snaps, new_snaps = hist.get(old_key), hist.get(new_key)
        if not old_snaps or not new_snaps:
            continue
        prior = [s for s in old_snaps if s["d"] < day]
        remaining = [s for s in old_snaps if s["d"] > day]
        if not prior or not any(s["d"] == day and s["p"] for s in new_snaps):
            continue
        target_before = [s for s in new_snaps if s["d"] < day]
        target_at_start = next(
            (s for s in reversed(target_before) if s["d"] <= prior[0]["d"]), None)
        if (target_at_start and (target_at_start["p"] or target_at_start["a"])) or any(
            (s["p"] or s["a"]) and s["d"] >= prior[0]["d"]
            for s in target_before
        ):
            continue
        for snap in prior:
            snap.setdefault("pos", old_pos)
        for snap in new_snaps:
            snap.setdefault("pos", new_pos)
        hist[new_key] = sorted(prior + new_snaps, key=lambda s: s["d"])
        if remaining:
            hist[old_key] = remaining
        else:
            del hist[old_key]

def card_history(squad_texts, pool_texts, squad_now, pool_now, today):
    def by_day(texts, now, parser):
        days = {d: parser(t) for d, t in reversed(texts)}
        if now is not None:
            days[today.isoformat()] = parser(now)
        return days

    squads = by_day(squad_texts, squad_now, _squad_states)
    pools = by_day(pool_texts, pool_now, _pool_states)
    cur_sq, cur_pool, last, names, hist = {}, {}, {}, {}, {}
    for d in sorted(set(squads) | set(pools)):
        cur_sq = squads.get(d, cur_sq)
        cur_pool = pools.get(d, cur_pool)
        for k in set(cur_sq) | set(cur_pool) | set(last):
            sq, pl = cur_sq.get(k), cur_pool.get(k)
            if sq or pl:
                names[k[0]] = (sq or pl)[0]
            snap = {"a": sq[1] if sq else [], "p": pl[1] if pl else None}
            if not snaps_close(snap, last.get(k)):
                hist.setdefault(k, []).append({"d": d, **snap})
                last[k] = snap
    _join_position_changes(hist)
    out = {}
    for (n, pos), snaps in hist.items():
        out.setdefault(names[n], {})[pos] = snaps
    return out

def published_cards(squads):
    return {(c["id"], norm(p["name"]), p["pos"], f"{p['rating']:.2f}"): p["card"]
            for c in squads.get("countries", []) for p in c["players"] + (c.get("dropouts") or []) if p.get("card")}

def add_dropped_cards(country, dropouts, history, art, cached=lambda *card: None):
    by_name = {norm(name): cards for name, cards in history.items()}
    for d in dropouts:
        name = norm(d["name"])
        held = [s for pos, snaps in by_name.get(name, {}).items() for s in snaps
                if s["p"] and s["d"] < d["dropped"] and s.get("pos", pos) == d["pos"]]
        d["card_type"] = max(held, key=lambda s: s["d"])["p"][1] if held else "Standard"
        d["card"] = (cached(country, d["name"], d["pos"], d["card_type"], d["rating"])
                     or art.get((country, name, d["pos"], f"{d['rating']:.2f}")))

def add_dropped_positions(dropouts, pool_texts):
    for d in dropouts:
        row = next((row for day, rows in pool_texts if day < d["dropped"] for row in rows
                    if norm(row["name"]) == norm(d["name"]) and row["pos"] == d["pos"]), None)
        if row:
            d["prof"], d["semi"] = row["prof"], row["semi"]

def squad_history(texts, current, today):
    chrono = [(d, squad_members(t)) for d, t in reversed(texts)]
    chrono.append((today.isoformat(), {norm(p["name"]): p for p in current}))
    names = {n for _, members in chrono for n in members}
    callups, joined, dropouts = {}, {}, []
    for n in names:
        present = [n in members for _, members in chrono]
        runs = sum(1 for i, x in enumerate(present) if x and (i == 0 or not present[i - 1]))
        callups[n] = runs
        last = max(i for i, x in enumerate(present) if x)
        start = last
        while start > 0 and present[start - 1]:
            start -= 1
        if present[-1]:
            joined[n] = chrono[start][0]
            continue
        info = chrono[last][1][n]
        since, dropped = chrono[start][0], chrono[last + 1][0]
        dropouts.append({
            "name": info["name"], "pos": info["pos"], "rating": info["rating"],
            "number": info["number"], "squad": info["squad"], "section": info["section"],
            "since": since, "dropped": dropped,
            "days": (datetime.fromisoformat(dropped) - datetime.fromisoformat(since)).days,
            "callups": runs,
        })
    dropouts.sort(key=lambda d: (d["dropped"], d["rating"], d["name"], d["pos"]), reverse=True)
    return callups, joined, dropouts

RATING_TOLERANCE = 1.0

def was_there(key, rating, cards):
    return any(abs(other - rating) <= RATING_TOLERANCE for other in cards.get(key, ()))

def snaps_close(a, b):
    if a is None or b is None:
        return a == b
    if len(a["a"]) != len(b["a"]) or (a["p"] is None) != (b["p"] is None):
        return False
    for x, y in zip(a["a"], b["a"]):
        if x[:4] != y[:4] or abs(x[4] - y[4]) > RATING_TOLERANCE:
            return False
    if a["p"] is not None:
        if a["p"][1:] != b["p"][1:] or abs(a["p"][0] - b["p"][0]) > RATING_TOLERANCE:
            return False
    return True

def compute_since(versions, key, rating):
    since = None
    for date, cards in versions:
        if was_there(key, rating, cards):
            since = date
        else:
            break
    return since

def held_since(cards, held):
    start = None
    for day in sorted({snap["d"] for snaps in cards.values() for snap in snaps}):
        spots = [spot for snaps in cards.values()
                 for spot in next((snap["a"] for snap in reversed(snaps) if snap["d"] <= day), [])]
        start = (start or day) if any(held(spot) for spot in spots) else None
    return start

def add_serving_dates(players, history):
    by_name = {norm(name): cards for name, cards in history.items()}
    for p in players:
        cards = by_name.get(norm(p["name"]), {})
        p["posSince"] = held_since({p["pos"]: cards.get(p["pos"], [])}, lambda spot: True) or p["since"]
        p["numberSince"] = held_since(cards, lambda spot: spot[3] == p["number"]) or p["since"]

def load_game_data(db_path):
    conn = sqlite3.connect(db_path)
    rows, cards = {}, {}
    for country, pid, name, pos, rating, card_type in conn.execute(
        "SELECT g.country, g.player_id, p.name, g.position, g.rating, g.card_type "
        "FROM game_data g JOIN players p ON p.player_id = g.player_id"
    ):
        rows.setdefault(country, []).append((str(pid), name, pos, rating))
        cards[(country, str(pid), pos)] = card_type
    conn.close()
    return rows, cards

def find_tm_id(rows, player, override, country):
    if override:
        return str(override)
    shared = get_manual_override(country, player["name"], player["pos"])
    if shared:
        return str(shared["player_id"])
    target = norm(player["name"])
    exact = {pid for pid, name, pos, _ in rows if norm(name) == target and pos == player["pos"]}
    if len(exact) == 1:
        return exact.pop()
    named = {pid for pid, name, _, _ in rows if norm(name) == target}
    return named.pop() if len(named) == 1 else None


def load_cache():
    data = read_json(CACHE_PATH, None)
    if data is None:
        return {"fotmob": {}, "transfermarkt": {}, "tm_null": {}}
    if "fotmob" in data or "transfermarkt" in data:
        data.setdefault("fotmob", {})
        data.setdefault("transfermarkt", {})
        data.setdefault("tm_null", {})
        data.setdefault("tm_err", {})
        return data
    return {"fotmob": {k: v for k, v in data.items() if v},
            "transfermarkt": {}, "tm_null": {}, "tm_err": {}}

def save_cache(cache):
    imgcache.save(cache)

def vacant_starters(rows):
    vacant = {}
    for row in rows:
        if row["section"] == "starters" and not row["name"]:
            vacant.setdefault(row["squad"], []).append(row["slot"])
    return vacant

def _assign_medals(players):
    for p in players:
        p["tenureRank"] = 0
    ranked = sorted(players, key=lambda p: (p["since"], -p["rating"], p["name"]))
    for i, p in enumerate(ranked[:3]):
        p["tenureRank"] = i + 1

def apply_player_history(country, players, texts, pool_texts, pool_now, today):
    versions = [(d, squad_cards(t)) for d, t in texts]
    pool_rows_now = {(norm(row["name"]), row["pos"]): row for row in pool_now or []}
    pool_versions = [(d, pool_cards(t)) for d, t in pool_texts] if pool_rows_now else []
    for p in players:
        dates = [compute_since(versions, (p["squad"], p["name"], p["pos"], p["number"]), p["rating"])]
        pool_row = pool_rows_now.get((norm(p["name"]), p["pos"]))
        if pool_row:
            dates.append(compute_since(pool_versions, pool_key(pool_row), pool_row["rating"]))
        since = (today.isoformat() if any(d is None for d in dates)
                 else max(dates))
        p["since"] = since
        p["days"] = (today - datetime.fromisoformat(since).date()).days
    for squad in SQUAD_KEYS:
        _assign_medals([p for p in players if p["squad"] == squad])
    callups, joined, dropouts = squad_history(texts, players, today)
    for p in players:
        p["callups"] = callups.get(norm(p["name"]), 1)
        p["joined"] = min(joined.get(norm(p["name"]), p["since"]), p["since"])
    if pool_now is not None:
        current = set(parse_pool(pool_now)) | {norm(p["name"]) for p in players}
        gone = {d["name"] for d in dropouts if norm(d["name"]) not in current}
        dropouts = [d for d in dropouts if norm(d["name"]) in current]
        if gone:
            log(f"  {country}: hiding {len(gone)} player(s) no longer in the pool")
    add_dropped_positions(dropouts, pool_texts)
    return dropouts

def nation_now(country):
    squad_path, pool_path = squad_file(country), players_path(country)
    squad = history_files.squad_rows(squad_path.read_text(encoding="utf-8")) if squad_path.is_file() else []
    pool = history_files.pool_rows(pool_path.read_text(encoding="utf-8")) if pool_path.is_file() else None
    return squad, pool

def nation_history_inputs(country, squad_now, pool_now, today, after=None, saved=((), ())):
    squad_versions = dict(saved[0])
    squad_versions.update(history_texts(REPO, f"squads/{country}.txt",
                                        old_paths(country, ".txt"), after))
    texts = [(d, history_files.squad_rows(squad_versions[d])) for d in sorted(squad_versions, reverse=True)]
    pool_texts = []
    if pool_now is not None:
        pool_versions = dict(saved[1])
        pool_versions.update(history_texts(REPO, f"players/{country}.csv",
                                           old_paths(country, "_players.txt"), after))
        pool_texts = [(d, history_files.pool_rows(pool_versions[d])) for d in sorted(pool_versions, reverse=True)]
    if country in SPLIT_NAMES:
        texts = [(d, split_shared_names(country, t)) for d, t in texts]
        pool_texts = [(d, split_shared_names(country, t)) for d, t in pool_texts]
    renames = detect_renames(texts, pool_texts, squad_now, pool_now, today)
    if renames:
        log(f"  {country}: treating renames as one player: "
            + ", ".join(f"{o} -> {n}" for o, n in renames.items()))
        texts = [(d, apply_renames(t, renames)) for d, t in texts]
        pool_texts = [(d, apply_renames(t, renames)) for d, t in pool_texts]
    pool_texts, fixed = backfill_card_fixes(pool_texts, pool_now)
    if fixed:
        log(f"  {country}: card-type corrections carried back: {', '.join(fixed)}")
    return texts, pool_texts

def refresh_history():
    squads = json.load(open(SQUADS_PATH))
    countries = squads["countries"]
    pool_data = json.load(open(PLAYERS_PATH))["countries"]
    today = datetime.fromisoformat(squads["updated"][:10]).date()
    histories, art = {}, published_cards(squads)
    root, baseline, versions, saved_art = history_baseline(REPO)
    art = {**saved_art, **art}
    for country in countries:
        c = country["id"]
        squad_now, pool_now = nation_now(c)
        texts, pool_texts = nation_history_inputs(c, squad_now, pool_now, today, root, versions.get(c, ((), ())))
        raw_players = squad_players(squad_now)
        published = country["players"]
        identity = lambda p: (p["name"], p["pos"], p["squad"], p["section"],
                              p["slot"], p["number"], p["rating"])
        if [identity(p) for p in raw_players] != [identity(p) for p in published]:
            raise ValueError(f"{c}: published squads differ from current local squad file")
        dropouts = apply_player_history(c, raw_players, texts, pool_texts, pool_now, today)
        histories[c] = card_history(texts, pool_texts, squad_now, pool_now, today)
        add_serving_dates(raw_players, histories[c])
        for current, rebuilt in zip(published, raw_players):
            for field in ("since", "days", "tenureRank", "callups", "joined", "posSince", "numberSince"):
                current[field] = rebuilt[field]
        old_drops = {norm(d["name"]): d for d in country["dropouts"]}
        pool_meta = {norm(p["name"]): p for p in pool_data.get(c, [])}
        for drop in dropouts:
            source = old_drops.get(norm(drop["name"])) or pool_meta.get(norm(drop["name"])) or {}
            drop["img"], drop["tm"] = source.get("img"), source.get("tm")
        country["dropouts"] = dropouts
        add_dropped_cards(c, dropouts, histories[c], art)
    write_json(SQUADS_PATH, squads)
    write_history(squads["updated"], baseline, histories)
    log(f"Refreshed squads.json and history.json: {len(histories)} nations.")

def reserve_pool(rows):
    pool = list(parse_pool(rows).values())
    for e in pool:
        saved = [reserve_store.entry(e["name"], r[0], r[2], r[1]) for r in e["rows"]]
        e["tm_id"] = next((s["pid"] for s in saved if s.get("pid")), None)
    return pool


def seed_reserve_cards(pool, cache, since, today):
    for e in pool:
        for pos, rating, card_type, *_ in e["rows"]:
            key = card_key(RESERVE, e["name"], pos, card_type, rating)
            card = reserve_store.entry(e["name"], pos, card_type, rating).get("card")
            hit = cache["cards"].get(key) or {}
            if not card or hit.get("status") == "confirmed":
                continue
            cache["miss"].pop(key, None)
            cache["cards"][key] = {
                "id": str(card["id"]), "type": card["type"], "ovr": card["ovr"], "max": card["max"],
                "rating": f"{rating:.2f}", "status": "likely",
                "t": hit["t"] if hit.get("id") == str(card["id"]) else today.isoformat(),
                "asof": since(e["name"], pos, card_type, rating)}


def build(only=()):
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(SQUADS_PATH), exist_ok=True)
    cache = load_cache()
    imgcache.merge_legacy(imgcache.load(), cache)
    fm_cache, tm_cache = cache["fotmob"], cache["transfermarkt"]
    overrides = read_json(OVERRIDES_PATH, {})

    previous, prev_ids, art = {}, set(), {}
    if os.path.exists(SQUADS_PATH):
        try:
            previous = json.load(open(SQUADS_PATH))
            prev_ids = {c["id"] for c in previous.get("countries", [])}
            art = published_cards(previous)
        except Exception:
            pass

    game_data, card_types = load_game_data(os.path.join(ROOT, "pes.db"))
    today = datetime.now(timezone.utc).date()

    out_countries, all_players, extras, pools, histories, card_since = [], [], [], {}, {}, {}
    root, baseline, versions, saved_art = history_baseline(REPO)
    art = {**saved_art, **art}
    nation_groups = groups()
    for group in GROUPS:
        for c in sorted(nation for nation, its_group in nation_groups.items() if its_group == group and (not only or nation in only)):
            squad_now, pool_now = nation_now(c)
            if not squad_now and pool_now is None:
                continue
            players = squad_players(squad_now)
            texts, pool_texts = nation_history_inputs(c, squad_now, pool_now, today, root, versions.get(c, ((), ())))
            card_since[c] = card_rows_since(pool_texts, today)
            ov = {norm(k): v for k, v in (overrides.get(c) or {}).items()
                  if not str(k).startswith("_")}
            for p in players:
                p["tm_id"] = find_tm_id(game_data.get(c, []), p, ov.get(norm(p["name"])), c)
                p["card_type"] = card_types.get((c, p["tm_id"], p["pos"])) or "Standard"
            dropouts = apply_player_history(c, players, texts, pool_texts, pool_now, today)
            pool = parse_pool(pool_now) if pool_now is not None else {}
            for d in dropouts:
                d["tm_id"] = find_tm_id(game_data.get(c, []), d, ov.get(norm(d["name"])), c)
            for key, entry in pool.items():
                best = entry["rows"][0]
                entry["tm_id"] = find_tm_id(game_data.get(c, []),
                                            {"name": entry["name"], "pos": best[0], "rating": best[1]},
                                            ov.get(key), c)
            pools[c] = list(pool.values())
            histories[c] = card_history(
                texts, pool_texts, squad_now, pool_now, today)
            add_serving_dates(players, histories[c])
            flag = flag_for(c)
            if not flag:
                log(f"  WARNING: no flag mapping for '{c}' — add it to "
                    f"ISO2 in efootball_build.py (flag will be blank).")
            out_countries.append({
        "id": c, "name": display_name(c), "flag": flag, "group": group,
                "players": players, "dropouts": dropouts,
                "vacant": vacant_starters(squad_now),
            })
            all_players.extend((c, p) for p in players)
            extras.extend((c, {**d, "days": -1}) for d in dropouts)
            extras.extend((c, {"name": e["name"], "tm_id": e["tm_id"], "days": -1})
                          for e in pools[c])
            log(f"  {group}/{c}: {len(players)} players")

    reserve_now = None if only else nation_now(RESERVE)[1]
    if reserve_now:
        _, reserve_texts = nation_history_inputs(RESERVE, [], reserve_now, today, root, versions.get(RESERVE, ((), ())))
        card_since[RESERVE] = card_rows_since(reserve_texts, today)
        pools[RESERVE] = reserve_pool(reserve_now)
        extras.extend((RESERVE, {"name": e["name"], "tm_id": e["tm_id"], "days": -1}) for e in pools[RESERVE])
        log(f"  reserve list: {len(pools[RESERVE])} players")

    out_countries.sort(key=lambda c: c["name"].lower())

    curr_ids = {c["id"] for c in out_countries}
    if prev_ids and not only:
        added = sorted(curr_ids - prev_ids)
        removed = sorted(prev_ids - curr_ids)
        if added:
            log(f"Nations added: {', '.join(added)}")
        if removed:
            log(f"Nations removed: {', '.join(removed)}")
        if not added and not removed:
            log("Nations unchanged.")

    _backfill_transfermarkt(all_players + ([] if only else extras), cache)

    club_cache = {} if only else siteclubs.refresh([e["tm_id"] for pool in pools.values() for e in pool], today, log)

    card_cache = load_card_cache()
    if RESERVE in pools:
        seed_reserve_cards(pools[RESERVE], card_cache, card_since[RESERVE], today)
    card_wants = [(c, p["name"], p["pos"], p["card_type"], p["rating"], p.get("days") or 0)
                  for c, p in all_players]
    if not only:
        card_wants += [(c, e["name"], r[0], r[2], r[1], None) for c, pool in pools.items()
                       for e in pool for r in e["rows"]]
    listed = {(c, norm(e["name"]), r[0], r[2]): r[3].split(",")[0] for c, pool in pools.items()
              for e in pool for r in e["rows"]}
    card_wants = [(*w[:5], card_since[w[0]](*w[1:5]), w[5], listed.get((w[0], norm(w[1]), w[2], w[3])))
                  for w in card_wants]
    _backfill_cards(card_wants, card_cache, today, prune=not only)

    def card_img(c, name, pos, card_type, rating):
        hit = card_cache["cards"].get(card_key(c, name, pos, card_type, rating))
        return cardfetch.card_image(hit["id"]) if hit else None

    def photo(country, name, tm_id):
        url = tm_cache.get(tm_id) if tm_id else None
        if url:
            return url
        fm_id = fm_cache.get(f"{country}|{norm(name)}")
        return FOTMOB_IMG.format(id=fm_id) if fm_id else None

    def tm_link(tm_id):
        return TM_LINK.format(id=tm_id) if tm_id else None

    for c in out_countries:
        for p in c["players"]:
            p["img"] = photo(c["id"], p["name"], p["tm_id"])
            if p["tm_id"]:
                p["tm"] = TM_LINK.format(id=p["tm_id"])
            p["card"] = card_img(c["id"], p["name"], p["pos"], p["card_type"], p["rating"])
            p.pop("tm_id", None)
        for d in c["dropouts"]:
            d["img"] = photo(c["id"], d["name"], d["tm_id"])
            d["tm"] = tm_link(d.pop("tm_id"))
        add_dropped_cards(c["id"], c["dropouts"], histories[c["id"]], art, card_img)

    squad_managers.attach_recommendations(
        out_countries, carddetails.load(),
        read_optional_json(squad_managers.CACHE_PATH),
    )

    if only:
        kept = [c for c in previous.get("countries", []) if c["id"] not in curr_ids]
        previous["countries"] = sorted(kept + out_countries, key=lambda c: c["name"].lower())
        write_json(SQUADS_PATH, previous)
        save_cache(cache)
        return

    out = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "source": REPO_URL,
        "countries": out_countries,
    }
    write_json(SQUADS_PATH, out)
    def card_id(c, e, r):
        return str((card_cache["cards"].get(card_key(c, e["name"], r[0], r[2], r[1])) or {}).get("id") or "")

    aliases = load_card_names()

    def release_row(c, e, r):
        hit = card_cache["cards"][card_key(c, e["name"], r[0], r[2], r[1])]
        return {"card": str(hit["id"]), "pid": str(e["tm_id"]), "name": e["name"], "pos": r[0], "ovr": hit.get("ovr"),
                "asof": hit.get("asof"), "country": e.get("nation") or c,
                "query": aliases.get((c, norm(e["name"])), e["name"])}

    club_names = add_card_clubs(pools, card_id, club_cache, today, release_row)
    write_json(PLAYERS_PATH, {
        "updated": out["updated"],
        "clubs": club_names,
        "clubLeagues": siteclubs.club_leagues(club_names, club_cache, today, log),
        "countries": {c: [{"name": e["name"], "recent": e["recent"],
                           "rows": [r + [card_img(c, e["name"], r[0], r[2], r[1]), club]
                                    for r, club in zip(e["rows"], e["clubs"])],
                           "img": photo(c, e["name"], e["tm_id"]), "tm": tm_link(e["tm_id"]),
                           **({"nation": e["nation"]} if c == RESERVE else {})}
                          for e in pool] for c, pool in pools.items()},
    }, compact=True)
    write_history(out["updated"], baseline, histories)
    save_cache(cache)

    carddetails.publish(carddetails.site_cards(), carddetails.load())

    cards = sum(1 for c in out_countries for p in c["players"] if p["card"])
    have = sum(1 for c in out_countries for p in c["players"] if p["img"])
    tot = sum(len(c["players"]) for c in out_countries)
    log(f"Wrote squads.json: {len(out_countries)} nations, {have}/{tot} photos "
        f"({sum(1 for v in tm_cache.values() if v)} via Transfermarkt backfill), "
        f"{cards}/{tot} card images.")

def add_card_clubs(pools, card_id, club_cache, today, release_row):
    standard = cachedb.efhub_all()
    cards = [(e, card_id(c, e, r), c, r) for c, pool in pools.items() for e in pool for r in e["rows"]]
    groups = [siteclubs.cards_to_check([(card_id(c, e, r), r[2]) for r in e["rows"]],
                                       siteclubs.club_of(club_cache, e["tm_id"]), standard)
              for c, pool in pools.items() if c != RESERVE for e in pool]
    reserves = [(e, [card for card in (card_id(RESERVE, e, r) for r in e["rows"]) if card]) for e in pools.get(RESERVE, [])]
    siteclubs.refresh_cards([*groups, *(ids for _, ids in reserves)], log, club_cache,
                            need_nation={card for _, ids in reserves for card in ids})
    for e, ids in reserves:
        e["nation"] = next((club_cache["nations"][card] for card in ids if card in club_cache["nations"]), None)
    nations = {n for c in pools if c != RESERVE for n in (c.replace("-", " "), display_name(c))} | set(cardfetch.NATION_LABELS.values())
    folded = {clubs.fold(n) for n in nations}
    rows = [((standard.get(card) or {}).get("club") or club_cache["cards"].get(card),
             siteclubs.club_of(club_cache, e["tm_id"])) for e, card, _, _ in cards]
    clubless = [(e, card, c, r, current) for (e, card, c, r), (club, current) in zip(cards, rows)
                if card in club_cache["cards"] and e["tm_id"] and not siteclubs.club_on_card(club, folded)
                and not (current and r[2] == "Epic")]
    dated = {card for _, card, _, r, _ in clubless if r[2] in ("BigTime", "Epic")}
    siteclubs.refresh_past([(card, e["tm_id"]) for e, card, *_ in clubless if card in dated], today, log, club_cache)
    siteclubs.refresh_released([{**release_row(c, e, r), "current": current or ""} for e, card, c, r, current in clubless
                                if card not in dated or current and not siteclubs.past_club(club_cache, card)],
                               today, log, club_cache)
    released = club_cache["released"]
    siteclubs.refresh_past([(card, e["tm_id"]) for e, card, *_ in clubless if released.get(card) == ""],
                           today, log, club_cache)

    def club_then(card, current):
        found = siteclubs.past_club(club_cache, card), siteclubs.released_club(club_cache, card)
        return next(filter(None, found if card in dated else reversed(found)), None if card in released else current)

    then = {card: club_then(card, current) for _, card, _, _, current in clubless}
    rows = [(club, then.get(card, current)) for (_, card, _, _), (club, current) in zip(cards, rows)]
    ids, names = siteclubs.resolve(rows, nations, club_cache["clubs"])
    for e, *_ in cards:
        e["clubs"] = []
    for (e, *_), club in zip(cards, ids):
        e["clubs"].append(club)
    return dict(sorted(names.items()))

def card_key(country, name, pos, card_type, rating):
    group = cardfetch.card_group(card_type)
    level = str(int(float(rating))) if group in cardfetch.RATED else ""
    return f"{country}|{norm(name)}|{pos}|{group}|{level}"

def card_rows_since(pool_texts, today):
    since, alive = {}, None
    for d, pool in pool_texts:
        rows = {(norm(row["name"]), row["pos"], cardfetch.card_group(row["card"]), f"{row['rating']:.2f}")
                for row in pool}
        alive = rows if alive is None else alive & rows
        for row in alive:
            since[row] = d
    return lambda name, pos, card_type, rating: since.get(
        (norm(name), pos, cardfetch.card_group(card_type), f"{float(rating):.2f}"), today.isoformat())

def load_card_cache():
    data = read_json(CARD_CACHE_PATH, {})
    data.setdefault("cards", {})
    data.setdefault("miss", {})
    return data

def save_card_cache(data):
    os.makedirs(os.path.dirname(CARD_CACHE_PATH), exist_ok=True)
    write_json(CARD_CACHE_PATH, {"cards": dict(sorted(data["cards"].items())),
                                 "miss": dict(sorted(data["miss"].items()))})

def _card_due(entry, today, ttl_days):
    if not entry:
        return True
    return (today - datetime.fromisoformat(entry["t"]).date()).days >= ttl_days

def _wanted_type(card_type):
    if CARD_TYPE_FILTER == "special":
        return card_type != "Standard"
    if CARD_TYPE_FILTER == "standard":
        return card_type == "Standard"
    return True

def load_card_names():
    data = read_json(CARD_NAMES_PATH, {})
    return {(c, norm(k)): v for c, names in data.items() if not c.startswith("_")
            for k, v in names.items()}

def _efhub_build_cards():
    by_rating = defaultdict(dict)
    details = carddetails.load()
    try:
        rows = carddetails._rows(carddetails.BUILDS_PATH)
    except FileNotFoundError:
        return by_rating
    for row in rows:
        card_id = row["card_id"]
        entry = details.get(card_id)
        kind = playerfile.CARD_TYPES.get(row["type"].lower().replace(" ", ""))
        if not kind or not carddetails.has_full_details(entry) or entry.get("ovr") is None:
            continue
        if entry.get("pos") != row["card_position"]:
            continue
        try:
            stats = carddetails.trained(carddetails._untrained(entry), carddetails._levels(row))
            rating = f"{carddetails.rate(entry, stats):.2f}"
        except (KeyError, TypeError, ValueError):
            continue
        key = norm(row["player"]), row["card_position"], cardfetch.card_group(kind), rating
        by_rating[key][card_id] = {"id": card_id, "type": kind, "ovr": entry["ovr"], "max": None}
    return by_rating


def _backfill_cards(wants, cache, today, prune=True):
    cards, miss = cache["cards"], cache["miss"]
    aliases = load_card_names()
    queue, seen = [], set()
    for c, name, pos, card_type, rating, since, days, alt_pos in wants:
        key = card_key(c, name, pos, card_type, rating)
        if key in seen:
            continue
        seen.add(key)
        standard = card_type == "Standard"
        as_of = None if standard else since
        prio = (0 if days is not None else 2) + (1 if standard else 0), -(days or 0)
        newest = bool(as_of) and as_of > CARD_NEWEST_AFTER
        if newest:
            prio = -1, prio[1]
        hit = cards.get(key)
        if card_type not in cardfetch.WANTED or not _wanted_type(card_type):
            continue
        rated = f"{float(rating):.2f}"
        if hit:
            if "rating" not in hit and (standard or hit.get("asof") in (None, as_of)):
                hit["rating"] = rated
            if hit.get("status") == "confirmed" and not standard and "asof" not in hit:
                hit["asof"] = as_of
            rerated = not standard and hit.get("rating") != rated
            if rerated or (not standard and hit.get("status") != "confirmed"
                           and hit.get("asof") != as_of):
                queue.append(((-1, prio[1]) if rerated else prio, key, name, pos, card_type, rating, as_of, alt_pos, newest, rerated))
        elif miss.get(key) and miss[key].get("asof") != as_of:
            queue.append((prio, key, name, pos, card_type, rating, as_of, alt_pos, newest, False))
        elif _card_due(miss.get(key), today, CARD_TTL_DAYS):
            queue.append((prio, key, name, pos, card_type, rating, as_of, alt_pos, newest, False))
    if prune:
        for store in (cards, miss):
            for key in [k for k in store if k not in seen]:
                del store[key]
    queue.sort(key=lambda q: q[0])
    if not queue:
        save_card_cache(cache)
        log("Cards: nothing to look up.")
        return
    log(f"Cards: {len(queue)} card(s) due, request budget {CARD_LIMIT}.")
    used = blocked = found = missed = done = 0
    verified = _efhub_build_cards()
    remaining = []
    stamp = today.isoformat()
    for item in queue:
        _, key, name, pos, card_type, rating, as_of, _, _, rerated = item
        match_key = norm(name), pos, cardfetch.card_group(card_type), f"{float(rating):.2f}"
        prev = cards.get(key) or miss.get(key) or {}
        bad = [] if rerated else prev.get("bad", [])
        matches = [card for id, card in verified.get(match_key, {}).items() if id not in bad]
        if len(matches) != 1:
            remaining.append(item)
            continue
        match = matches[0]
        entry = {**match, "rating": match_key[3], "status": "confirmed", "t": stamp}
        if prev.get("id") == match["id"]:
            entry["max"] = prev.get("max")
        if as_of:
            entry["asof"] = as_of
        if bad:
            entry["bad"] = bad
        cards[key] = entry
        miss.pop(key, None)
        found += 1
        log(f"  efHUB      {name} ({pos}, {card_type} {rating:g}, #{match['id']})")
    for _prio, key, name, pos, card_type, rating, as_of, alt_pos, newest, rerated in remaining:
        prev = cards.get(key) or miss.get(key) or {}
        bad = [] if rerated else prev.get("bad", [])
        if used >= CARD_LIMIT:
            break
        if used:
            time.sleep(CARD_DELAY)
        if rerated:
            log(f"  rating changed {name} ({pos}, {card_type}): "
                f"{prev.get('rating', '?')} -> {float(rating):.2f}, looking up again")
        try:
            country = key.split("|", 1)[0]
            card, n = cardfetch.resolve(aliases.get((country, norm(name)), name), pos, card_type, rating,
                                        delay=CARD_DELAY, exclude=frozenset(bad), as_of=as_of,
                                        alt_pos=alt_pos, newest=newest, country=country)
            used += n
            blocked = 0
        except cardfetch.Unavailable as e:
            used += 1
            blocked += 1
            log(f"  unavailable {name} ({pos}, {card_type} {rating:g}): {e}")
            if blocked >= CARD_BLOCK_ABORT:
                log("Cards: search unavailable — stopping early.")
                break
            continue
        stamp = today.isoformat()
        if card:
            if card_type == "Standard":
                status = "confirmed"
            elif prev.get("status") == "confirmed" and prev.get("id") == card["id"]:
                status = "confirmed"
            else:
                status = "likely"
            entry = {"id": card["id"], "type": card["type"], "ovr": card["ovr"],
                     "max": card["max"], "rating": f"{float(rating):.2f}",
                     "status": status, "t": stamp}
            if as_of:
                entry["asof"] = as_of
            if card.get("approx"):
                entry["approx"] = True
            if bad:
                entry["bad"] = bad
            cards[key] = entry
            miss.pop(key, None)
            found += 1
            approximate = " — approximate rating match" if card.get("approx") else ""
            log(f"  ok   {name} ({pos}, {card_type} {rating:g}, #{card['id']}){approximate}")
        else:
            entry = {"n": (miss.get(key) or {}).get("n", 0) + 1, "t": stamp}
            if as_of:
                entry["asof"] = as_of
            if bad:
                entry["bad"] = bad
            cards.pop(key, None)
            miss[key] = entry
            missed += 1
            log(
                f"  null {name} ({pos}, {card_type} {rating:g}) — "
                f"no matching card after {n} search request(s)"
            )
        done += 1
        if done % 25 == 0:
            save_card_cache(cache)
    save_card_cache(cache)
    log(f"Cards: {found} found, {missed} missing, {used} request(s).")

def _record_photo(cache, tid, name, days, url):
    if url:
        cache["transfermarkt"][tid] = url
        cache["tm_null"].pop(tid, None)
        cache["tm_err"].pop(tid, None)
        log(f"  ok   {name} (#{tid}, {days}d)")
        return
    n = cache["tm_null"].get(tid, 0) + 1
    cache["tm_null"][tid] = n
    if n >= TM_NULL_LIMIT:
        log(f"  null {name} (#{tid}) — giving up after {n} null result(s)")
    else:
        log(f"  null {name} (#{tid}) — attempt {n}/{TM_NULL_LIMIT}, will retry")

def _photos_from_api(queue, cache):
    answered = set()
    for batch in tmfetch.batches(queue):
        try:
            found = tmfetch.api_portraits([tid for tid, _ in batch])
        except tmfetch.Blocked as e:
            log(f"Transfermarkt: the JSON API did not answer ({e}). Reading profile pages instead.")
            break
        for tid, (days, name) in batch:
            if tid in found:
                _record_photo(cache, tid, name, days, found[tid])
        answered.update(found)
    return [item for item in queue if item[0] not in answered]

def _backfill_transfermarkt(all_players, cache):
    tm_cache = cache["transfermarkt"]
    tm_null = cache.setdefault("tm_null", {})
    tm_err = cache.setdefault("tm_err", {})
    pending = {}
    for _, p in all_players:
        tid = p["tm_id"]
        if not tid or tm_cache.get(tid):
            continue
        if tm_null.get(tid, 0) >= TM_NULL_LIMIT or tm_err.get(tid, 0) >= TM_ERROR_LIMIT:
            continue
        if tid not in pending or p["days"] > pending[tid][0]:
            pending[tid] = (p["days"], p["name"])
    queue = sorted(pending.items(), key=lambda kv: -kv[1][0])
    if not queue:
        log("Transfermarkt: nothing to backfill.")
        return
    log(f"Transfermarkt: resolving {len(queue)} photo(s).")
    queue = _photos_from_api(queue, cache)[:TM_DAILY_LIMIT]
    if not queue:
        save_cache(cache)
        return
    log(f"Transfermarkt: reading {len(queue)} profile page(s) (limit {TM_DAILY_LIMIT}).")
    blocked = 0
    for tid, (days, name) in queue:
        url = None
        was_blocked = False
        for attempt in range(TM_BLOCKED_RETRIES + 1):
            try:
                url = tmfetch.resolve_portrait(tid)
                blocked = 0
                break
            except tmfetch.Blocked as e:
                if attempt < TM_BLOCKED_RETRIES:
                    log(f"  blocked {name} (#{tid}) — waiting {TM_BLOCKED_WAIT:.0f}s "
                        f"(retry {attempt + 1}/{TM_BLOCKED_RETRIES})")
                    time.sleep(TM_BLOCKED_WAIT)
                    continue
                blocked += 1
                was_blocked = True
                log(f"  blocked {name} (#{tid}): {e}")
                if blocked >= TM_BLOCK_ABORT:
                    log(f"Transfermarkt: still blocked after retries ({blocked} in a "
                        f"row) — stopping early, no retry counters touched.")
                break
            except Exception as e:
                n = tm_err.get(tid, 0) + 1
                tm_err[tid] = n
                if n >= TM_ERROR_LIMIT:
                    log(f"  fail {name} (#{tid}): {e} — giving up after {n} error(s)")
                else:
                    log(f"  fail {name} (#{tid}): {e} — attempt {n}/{TM_ERROR_LIMIT}, will retry")
                url = "error"
                break
        if blocked >= TM_BLOCK_ABORT:
            break
        if was_blocked:
            continue
        if url == "error":
            continue
        _record_photo(cache, tid, name, days, url)
    if tmfetch.strategy_used():
        log(f"Transfermarkt: reachable via the '{tmfetch.strategy_used()}' strategy.")
    save_cache(cache)

if __name__ == "__main__":
    if sys.argv[1:] == ["--history-only"]:
        refresh_history()
    elif sys.argv[1:2] == ["--nations"]:
        build(only=set(sys.argv[2:]))
    else:
        build()
