import difflib
import functools
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

import cachedb
import gamever

SEARCH_URL = "https://pesdb.net/efootball/players/"
NATIONS_URL = "https://pesdb.net/search-options.php?catalog=nationalities"
CARD_IMG = "https://efimg.com/efootballhub22/images/player_cards/{id}_l.png"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
POSITIONS = ["GK", "CB", "LB", "RB", "DMF", "CMF", "LMF", "RMF", "AMF", "LWF", "RWF", "SS", "CF"]
MAX_PAGES = 6
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_MAX_WAIT = 180
AVAILABILITY = ("standard", "unavailable")

LIST_TTL_HOURS = float(os.environ.get("EFOOTBALL_PESDB_LIST_TTL_HOURS", "24"))
LIST_MIN_INTERVAL = float(os.environ.get("EFOOTBALL_PESDB_MIN_INTERVAL", "6"))
LIST_MAX_PAGES = int(os.environ.get("EFOOTBALL_PESDB_LIST_MAX_PAGES", "60"))
REQUEST_LOG = []
PROGRESS = None

TYPE_LABELS = {
    "standard": "Standard",
    "epic": "Epic",
    "big time": "BigTime",
    "show time": "Showtime",
    "highlight": "Highlight",
    "trending": "Trending",
    "legendary": "Legendary",
    "strike arena": "StrikeArena",
}

WANTED = {
    "Standard": {"Standard"},
    "Epic": {"Epic", "BigTime"},
    "BigTime": {"Epic", "BigTime"},
    "Showtime": {"Showtime"},
    "Highlight": {"Highlight", "Trending"},
}
RATED = {"Standard", "Highlight"}

NATION_LABELS = {
    "central-african-republic": "Central African Rep.",
    "dpr-korea": "Korea DPR",
    "gambia": "The Gambia",
    "hong-kong": "Hong Kong, China",
    "macau-china": "Macau",
    "st-lucia": "Saint Lucia",
    "st-vincent-and-grenadines": "St Vincent & Grenadines",
    "turks-and-caicos-islands": "Turks and Caicos Is.",
    "usa": "United States",
}
PARTICLES = {"al", "el", "de", "da", "do", "dos", "das", "del", "di", "van", "von", "der", "den",
             "bin", "ben", "ibn", "abu", "le", "la"}
FOLDS = (("dzh", "j"), ("zh", "j"), ("kh", "h"), ("ch", "c"), ("sh", "s"), ("ph", "f"),
         ("x", "h"), ("y", "i"), ("w", "v"))
_nations = None

_CARD_RE = re.compile(r'<article class="efootball-result-card">(.*?)</article>', re.S)
_ID_RE = re.compile(r'href="/efootball/players/[^"]*?-(\d+)"')
_TYPE_RE = re.compile(r'class="card-type">([^<]*)<')
_ALT_RE = re.compile(r'alt="(?P<name>[^"]*?) — (?P<pos>[A-Z]+), OVR (?P<ovr>\d+), MAX (?P<max>\d+)"')


class Unavailable(Exception):
    pass


def norm(s):
    return _norm(s or "")


@functools.lru_cache(maxsize=65536)
def _norm(s):
    s = unicodedata.normalize("NFKD", s).lower()
    s = s.translate(str.maketrans({
        "æ": "ae", "ø": "o", "œ": "oe", "ß": "ss",
        "ł": "l", "đ": "d", "ð": "d", "þ": "th",
    }))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"(?<=\w)['\u2019\u02bc`](?=\w)", "", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _phonetic_token(token):
    token = token.replace("y", "i")
    token = re.sub(r"[aeiou]", "a", token)
    return re.sub(r"(.)\1+", r"\1", token)


def card_group(card_type):
    return "EpicBigTime" if card_type in ("Epic", "BigTime") else card_type


def card_image(card_id):
    return CARD_IMG.format(id=card_id)


def base_id(card_id):
    return int(card_id) & 0xFFFFFF


def _fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        REQUEST_LOG.append(time.time())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == RATE_LIMIT_RETRIES:
                raise Unavailable(f"HTTP {e.code}") from e
            try:
                wait = float(e.headers.get("Retry-After") or 60)
            except ValueError:
                wait = 60
            time.sleep(min(wait, RATE_LIMIT_MAX_WAIT) + 1)
        except Exception as e:
            if attempt == RATE_LIMIT_RETRIES:
                raise Unavailable(f"{type(e).__name__}: {e}") from e
            time.sleep(10 * (attempt + 1))


def parse_results(page):
    cards = []
    for block in _CARD_RE.findall(page):
        cid, ctype, alt = _ID_RE.search(block), _TYPE_RE.search(block), _ALT_RE.search(block)
        if not (cid and ctype and alt):
            continue
        label = html.unescape(ctype[1]).strip()
        cards.append({
            "id": cid[1],
            "name": html.unescape(alt["name"]).strip(),
            "type": TYPE_LABELS.get(label.lower(), label),
            "pos": alt["pos"],
            "ovr": int(alt["ovr"]),
            "max": int(alt["max"]),
        })
    return cards


def nation_id(country):
    global _nations
    fetched = _nations is None
    if fetched:
        _nations = {norm(n["label"]): n["id"] for n in json.loads(_fetch(NATIONS_URL))}
    return _nations.get(norm(NATION_LABELS.get(country, country.replace("-", " ")))), fetched


def search(name, pos, page=1, as_of=None, nation=None, ovr=None, availability=None, plays=None,
           sort="time_added", since=None):
    params = [("name", name)] if name else []
    if availability:
        if availability not in AVAILABILITY:
            raise ValueError(f"availability must be one of {AVAILABILITY}")
        params.append(("availability", availability))
    for p in ([pos] if isinstance(pos, str) else pos or []):
        params.append(("pos[]", str(POSITIONS.index(p))))
    if plays:
        params.append((f"{plays[0].lower()}[min]", str(plays[1])))
    if nation:
        params.append(("nationality_id", nation))
    if ovr is not None:
        params += [("overall_rating[min]", str(ovr)), ("overall_rating[max]", str(ovr))]
    params += [("sort", sort), ("order", "desc")]
    if since:
        params.append(("time_added[min]", since))
    if as_of:
        params.append(("time_added[max]", as_of))
    if page > 1:
        params.append(("page", str(page)))
    text = _fetch(f"{SEARCH_URL}?{urllib.parse.urlencode(params)}")
    if "efootball-result-grid" not in text and "efootball-result-card" not in text:
        raise Unavailable("unexpected page layout")
    has_next = 'rel="next"' in text
    return parse_results(text), has_next


def _progress(text):
    if PROGRESS:
        PROGRESS("pesdb", text)


def _pace(min_interval):
    if REQUEST_LOG:
        wait = REQUEST_LOG[-1] + min_interval - time.time()
        if wait > 0:
            time.sleep(wait)


def list_entries(prefix=""):
    return cachedb.pesdb_lists(prefix)


def list_fresh(entry):
    return gamever.list_fresh(entry, LIST_TTL_HOURS * 3600)


def standard_cards(country, pos=None, availability="standard", min_interval=None, refresh=False):
    if availability not in AVAILABILITY:
        raise ValueError(f"availability must be one of {AVAILABILITY}")
    if pos is None:
        return _all_positions(country, availability, min_interval, refresh)
    if pos not in POSITIONS:
        raise ValueError(f"unknown position {pos!r}")
    interval = LIST_MIN_INTERVAL if min_interval is None else min_interval
    key = f"{availability}|{norm(country)}|{pos}"
    hit = cachedb.pesdb_list_get(key)
    if hit and not refresh and list_fresh(hit):
        info = {k: hit[k] for k in ("pages", "truncated", "fetched_at", "nation_id")}
        return list(hit["cards"]), {**info, "requests": 0, "cached": True}

    requests = 0
    if _nations is None:
        _pace(interval)
    nation, fetched = nation_id(country)
    requests += fetched
    if not nation:
        raise ValueError(f"no pesdb nationality id for {country!r}")
    cards, seen, page, has_next = [], set(), 0, True
    while has_next and page < LIST_MAX_PAGES:
        page += 1
        _pace(interval)
        found, has_next = search(None, pos, page, nation=nation, availability=availability)
        requests += 1
        _progress(f"{country} {availability} {pos} list, page {page}: {len(found)} card(s)")
        for c in found:
            if c["id"] not in seen:
                seen.add(c["id"])
                cards.append(c)
    entry = {"cards": cards, "pages": page, "truncated": has_next, "fetched_at": time.time(),
             "nation_id": nation, "gv": gamever.tag()}
    cachedb.pesdb_list_put(key, entry)
    info = {k: entry[k] for k in ("pages", "truncated", "fetched_at", "nation_id")}
    return list(cards), {**info, "requests": requests, "cached": False}


def cached_standard_cards(country, pos, availability="standard"):
    hit = cachedb.pesdb_list_get(f"{availability}|{norm(country)}|{pos}")
    if hit and not hit["truncated"] and list_fresh(hit):
        return list(hit["cards"])
    return None


def ranked_cards(country, pos=None, plays=None, availability="standard", min_interval=None, label=None):
    if availability not in AVAILABILITY:
        raise ValueError(f"availability must be one of {AVAILABILITY}")
    positions = [pos] if isinstance(pos, str) else list(pos or [])
    what = ",".join(positions) or "any"
    if plays:
        what += f";{plays[0]}>={plays[1]}"
    key = f"{availability}|{norm(country)}|by-ovr:{what}"
    interval = LIST_MIN_INTERVAL if min_interval is None else min_interval
    entry = cachedb.pesdb_list_get(key)
    if not entry or not list_fresh(entry):
        entry = {"cards": [], "pages": 0, "truncated": True, "fetched_at": time.time(), "nation_id": None,
                 "gv": gamever.tag()}
    seen = {c["id"] for c in entry["cards"]}
    i = 0
    while True:
        while i < len(entry["cards"]):
            yield entry["cards"][i]
            i += 1
        if not entry["truncated"] or entry["pages"] >= LIST_MAX_PAGES:
            return
        if not entry["nation_id"]:
            if _nations is None:
                _pace(interval)
            entry["nation_id"] = nation_id(country)[0]
            if not entry["nation_id"]:
                raise ValueError(f"no pesdb nationality id for {country!r}")
        page = entry["pages"] + 1
        _pace(interval)
        found, has_next = search(None, positions, page, nation=entry["nation_id"], availability=availability,
                                 plays=plays, sort="overall_rating")
        _progress(f"{country} {availability} {label or what} by OVR, page {page}: {len(found)} card(s)")
        entry["pages"], entry["truncated"] = page, has_next
        for c in found:
            if c["id"] not in seen:
                seen.add(c["id"])
                entry["cards"].append(c)
        cachedb.pesdb_list_put(key, entry)


def _all_positions(country, availability, min_interval, refresh):
    cards, seen, infos = [], set(), []
    for pos in POSITIONS:
        found, info = standard_cards(country, pos, availability, min_interval, refresh)
        infos.append(info)
        for c in found:
            if c["id"] not in seen:
                seen.add(c["id"])
                cards.append(c)
    return cards, {"pages": sum(i["pages"] for i in infos), "truncated": any(i["truncated"] for i in infos),
                   "fetched_at": min(i["fetched_at"] for i in infos), "nation_id": infos[0]["nation_id"],
                   "requests": sum(i["requests"] for i in infos), "cached": all(i["cached"] for i in infos)}


_index = None


def _list_index():
    global _index
    stamp = cachedb.pesdb_list_stamp()
    if _index and _index[0] == stamp:
        return _index[1]
    seen, nation_lists = {}, {}
    for key, hit in list_entries().items():
        parts = key.split("|")
        if not isinstance(hit, dict) or len(parts) < 3:
            continue
        if parts[0] in AVAILABILITY:
            availability, nation, pos = parts[0], parts[1], parts[2]
        elif parts[0] == "search" and parts[1] in AVAILABILITY:
            availability, nation, pos = parts[1], None, None
        else:
            continue
        if not list_fresh(hit):
            continue
        at = hit.get("fetched_at", 0)
        ids = set()
        for c in hit.get("cards") or []:
            ids.add(str(c["id"]))
            seen.setdefault(str(c["id"]), []).append((at, availability, nation, c))
        if availability == "standard" and nation and not hit.get("truncated"):
            nation_lists.setdefault(nation, []).append((pos, at, ids))
    _index = (stamp, (seen, nation_lists))
    return _index[1]


def list_status(country, card_id):
    seen, nation_lists = _list_index()
    obs = list(seen.get(str(card_id), []))
    if not obs:
        return "unknown", None, None
    at, availability, _nation, card = max(obs, key=lambda o: o[0])
    if availability == "unavailable":
        return "unavailable", card, "unavailable"
    nation = norm(country)
    if any(o[2] == nation for o in obs):
        for pos, fetched, ids in nation_lists.get(nation, ()):
            if fetched > at and pos in (card["pos"], "*") \
                    and str(card_id) not in ids:
                where = "all-positions" if pos == "*" else pos
                return "missing", card, f"missing from the current {where} list"
    return "standard", card, None


def cards_named(names, country):
    names = {norm(n) for n in names if n}
    if not names:
        return []
    own, latest, homes, nations = norm(country), {}, {}, {}
    for key, hit in list_entries().items():
        parts = key.split("|")
        if not isinstance(hit, dict) or len(parts) < 3:
            continue
        if parts[0] in AVAILABILITY:
            availability, nation = parts[0], parts[1]
        elif parts[0] == "search" and parts[1] in AVAILABILITY:
            availability, nation = parts[1], None
        else:
            continue
        at = hit.get("fetched_at", 0)
        for c in hit.get("cards") or []:
            if norm(c["name"]) not in names or c.get("type", "Standard") != "Standard":
                continue
            cid = str(c["id"])
            if availability == "standard" and nation:
                homes.setdefault(cid, set()).add(nation)
                nations[cid] = nation
            if cid not in latest or at > latest[cid][0]:
                latest[cid] = (at, availability, c)
    out = []
    for cid, (_at, availability, c) in latest.items():
        if availability != "standard" or own in homes.get(cid, ()):
            continue
        out.append({**c, "nation": nations.get(cid)})
    return sorted(out, key=lambda c: -c["ovr"])


def known_cards(country, positions):
    nation, latest = norm(country), {}
    for cid, observations in _list_index()[0].items():
        mine = [(at, card) for at, availability, owner, card in observations
                if owner == nation and availability == "standard"]
        if mine:
            latest[cid] = max(mine, key=lambda o: o[0])[1]
    return sorted((c for c in latest.values() if c["pos"] in positions), key=lambda c: -c["ovr"])


def cached_search(name, pos, availability="standard", min_interval=None, refresh=False):
    if availability not in AVAILABILITY:
        raise ValueError(f"availability must be one of {AVAILABILITY}")
    interval = LIST_MIN_INTERVAL if min_interval is None else min_interval
    key = f"search|{availability}|{norm(name)}|{pos or '*'}"
    hit = cachedb.pesdb_list_get(key)
    if hit and not refresh and list_fresh(hit):
        return list(hit["cards"]), {"pages": hit["pages"], "truncated": hit["truncated"],
                                    "requests": 0, "cached": True}
    cards, seen, page, has_next, requests = [], set(), 0, True, 0
    while has_next and page < MAX_PAGES:
        page += 1
        _pace(interval)
        found, has_next = search(name, pos, page, availability=availability)
        requests += 1
        _progress(f"search '{name}'{' ' + pos if pos else ''} ({availability}), page {page}: {len(found)} card(s)")
        for c in found:
            if c["id"] not in seen:
                seen.add(c["id"])
                cards.append(c)
    cachedb.pesdb_list_put(key, {"cards": cards, "pages": page, "truncated": has_next, "fetched_at": time.time(),
                                 "gv": gamever.tag()})
    return list(cards), {"pages": page, "truncated": has_next, "requests": requests, "cached": False}


FIRST_NAME_SIMILARITY = 0.7


def _edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _token_match(a, b):
    if a == b:
        return True
    if len(a) == 1 or len(b) == 1:
        return a[0] == b[0]
    short, long = sorted((a, b), key=len)
    if len(short) >= 3 and long.startswith(short):
        return True
    limit = 2 if len(short) >= 8 else 1 if len(short) >= 4 else 0
    return limit > 0 and _edit_distance(a, b) <= limit


def _short_form(a, b):
    short, long = sorted((a, b), key=len)
    if len(short) < 2 or short[:2] != long[:2]:
        return False
    rest = iter(long)
    return all(ch in rest for ch in short)


def _first_names_alike(a, b):
    return (_token_match(a, b) or _short_form(a, b) or _phonetic_token(a) == _phonetic_token(b)
            or difflib.SequenceMatcher(None, a, b).ratio() >= FIRST_NAME_SIMILARITY)


def _tokens_match(short, long):
    used = set()
    for tok in short:
        hit = next((i for i, t in enumerate(long) if i not in used and _token_match(tok, t)), None)
        if hit is None:
            return False
        used.add(hit)
    return True


def name_score(want, got):
    a, b = norm(want).split(), norm(got).split()
    if not a or not b:
        return 0
    if a == b:
        return 3
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if _tokens_match(short, long):
        return 2
    if len(a) == len(b) == 2 and a[1] == b[1] and a[0][0] == b[0][0] and _first_names_alike(a[0], b[0]):
        return 2

    phonetic_a = [_phonetic_token(token) for token in a]
    phonetic_b = [_phonetic_token(token) for token in b]
    if len(phonetic_a) == len(phonetic_b) and phonetic_a == phonetic_b:
        return 1
    return 0


def _rating_value(card):
    return card["max"] if card["type"] == "Highlight" else card["ovr"]


def _rating_gap(card, rating):
    gap = abs(_rating_value(card) - rating)
    if card["type"] == "Trending":
        gap = min(gap, abs(card["max"] - rating))
    return gap


def _pick_card(cards, card_type, rating, strict):
    if card_type not in RATED or strict == "newest":
        return cards[0] if cards else None
    level = int(float(rating))
    exact = [c for c in cards if _rating_value(c) == level]
    if exact or strict == "exact":
        return exact[0] if exact else None
    near = [c for c in cards if abs(_rating_value(c) - level) <= 1]
    if strict == "near" and not near:
        return None
    best = min(near or cards, key=lambda c: (_rating_gap(c, level), cards.index(c)), default=None)
    return best and {**best, "approx": True}


def pick(cards, name, pos, card_type, rating, strict="exact", allow_phonetic=True):
    wanted = WANTED.get(card_type, {card_type})
    people = {}
    for c in cards:
        if c["pos"] == pos and c["type"] in wanted:
            people.setdefault(base_id(c["id"]), []).append(c)
    scores = (3, 2, 1) if allow_phonetic else (3, 2)
    for score in scores:
        hits = []
        for person_cards in people.values():
            if max(name_score(name, c["name"]) for c in person_cards) != score:
                continue
            card = _pick_card(person_cards, card_type, rating, strict)
            if card:
                hits.append(card)
        if len(hits) == 1:
            return hits[0]
        if hits:
            if score == 1:
                return None
            level = int(float(rating)) if card_type in RATED else None
            if level is None:
                return None
            hits.sort(key=lambda c: _rating_gap(c, level))
            gaps = [_rating_gap(c, level) for c in hits[:2]]
            return hits[0] if gaps[0] < gaps[1] else None
    return None


def _collect(query, name, pos, card_type, rating, delay, requests, exclude, as_of, strict="exact"):
    seen = []
    for page in range(1, MAX_PAGES + 1):
        if requests and delay:
            time.sleep(delay)
        cards, has_next = search(query, pos, page, as_of)
        requests += 1
        seen.extend(c for c in cards if c["id"] not in exclude)
        if not has_next or pick(seen, name, pos, card_type, rating, strict, allow_phonetic=False):
            break
    return seen, requests


def _fold(token):
    for a, b in FOLDS:
        token = token.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", token)


def loose_score(want, got):
    a = [_fold(t) for t in norm(want).split() if t not in PARTICLES]
    b = [_fold(t) for t in norm(got).split() if t not in PARTICLES]
    if not a or not b:
        return 0
    if sorted(a) == sorted(b) or "".join(a) == "".join(b):
        return 3
    shared = sum(1 for t in a if len(t) >= 4 and any(
        t == u or (min(len(t), len(u)) >= 5 and (t.startswith(u) or u.startswith(t))) for u in b))
    return min(shared, 2)


def pick_loose(cards, name, card_type, rating, min_score=1, newest=False):
    wanted = WANTED.get(card_type, {card_type})
    people = {}
    for c in cards:
        if c["type"] in wanted:
            people.setdefault(base_id(c["id"]), []).append(c)
    scored = sorted(((max(loose_score(name, c["name"]) for c in cs), cs) for cs in people.values()),
                    key=lambda x: -x[0])
    if not scored or scored[0][0] < min_score or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return _pick_card(scored[0][1], card_type, rating, "newest" if newest else "any")


def _resolve_by_nation(name, pos, card_type, rating, delay, exclude, as_of, requests, nation, newest=False):
    ovr = int(float(rating)) if card_type == "Standard" else None
    stages = [(pos, 1)] + ([(None, 3)] if ovr is not None else [])
    for at, min_score in stages:
        seen = []
        for page in range(1, MAX_PAGES + 1):
            if requests and delay:
                time.sleep(delay)
            cards, has_next = search(None, at, page, as_of, nation=nation, ovr=ovr)
            requests += 1
            seen += [c for c in cards if c["id"] not in exclude]
            if not has_next:
                break
        card = pick_loose(seen, name, card_type, rating, min_score, newest)
        if card:
            return card, requests
    return None, requests


def search_terms(name):
    tokens = norm(name).split()
    terms = [name]
    if len(tokens) > 1:
        terms += [t for t in [tokens[-1]] + tokens[:-1] if len(t) >= 4]
    return list(dict.fromkeys(terms))


def _resolve_at(name, pos, card_type, rating, delay, exclude, as_of, requests, newest=False):
    seen = []
    first = "newest" if newest else "exact"
    for query in search_terms(name):
        found_now, requests = _collect(query, name, pos, card_type, rating, delay, requests, exclude, as_of, first)
        seen += [c for c in found_now if c["id"] not in {s["id"] for s in seen}]
        found = pick(seen, name, pos, card_type, rating, first) or \
            pick(seen, name, pos, card_type, rating, strict="near")
        if found:
            return found, requests
    return pick(seen, name, pos, card_type, rating, strict="any"), requests


def resolve(name, pos, card_type, rating, delay=0.0, exclude=frozenset(), as_of=None, alt_pos=None,
            newest=False, country=None):
    requests = 0
    for at in dict.fromkeys(p for p in (pos, alt_pos) if p in POSITIONS):
        for when in dict.fromkeys((as_of, None)):
            card, requests = _resolve_at(name, at, card_type, rating, delay, exclude, when, requests, newest)
            if card:
                return card, requests
    if not country:
        return None, requests
    if _nations is None and requests and delay:
        time.sleep(delay)
    nation, fetched = nation_id(country)
    requests += fetched
    if not nation:
        return None, requests
    card, requests = _resolve_by_nation(name, pos, card_type, rating, delay, exclude, as_of, requests, nation,
                                        newest)
    return (card and {**card, "approx": True} if card_type != "Standard" else card), requests


if __name__ == "__main__":
    if len(sys.argv) not in (5, 6):
        sys.exit("usage: cardfetch.py NAME POS CARD_TYPE RATING [COUNTRY]")
    card, n = resolve(*sys.argv[1:5], delay=3, country=sys.argv[5] if len(sys.argv) == 6 else None)
    print(card, card_image(card["id"]) if card else None, f"({n} request(s))")
