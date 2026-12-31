import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cachedb
import gamever
from common.pace import wait_until

BASE_URL = "https://efhub.com"
PLAYER_URL = BASE_URL + "/players/{id}"
BOOSTS_URL = BASE_URL + "/data/boosts.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
MIN_INTERVAL = float(os.environ.get("EFOOTBALL_EFHUB_MIN_INTERVAL", "6"))
TTL_DAYS = int(os.environ.get("EFOOTBALL_EFHUB_TTL_DAYS", "30"))
WIDE_RATING_REVISION = 1
REQUEST_LOG = []
PROGRESS = None


class EfhubError(Exception):
    pass


class Blocked(EfhubError):
    pass


POSITION_COLUMN = {
    "GK": 0, "CB": 1, "LB": 2, "RB": 3, "DMF": 4, "CMF": 5, "LMF": 6,
    "RMF": 7, "AMF": 8, "LWF": 9, "RWF": 10, "SS": 11, "CF": 12,
}

WEIGHTS = [
    186, 136, 49, 49, 61, 37, 12, 12, 37, 49, 49, 62, 99,
    0, 14, 61, 61, 61, 98, 98, 98, 171, 159, 159, 173, 210,
    13, 27, 86, 86, 122, 171, 171, 171, 196, 159, 159, 210, 123,
    0, 14, 61, 61, 37, 98, 122, 110, 122, 159, 159, 123, 62,
    0, 0, 37, 37, 24, 49, 61, 73, 73, 86, 86, 86, 37,
    27, 41, 61, 61, 122, 208, 135, 135, 196, 73, 73, 99, 37,
    40, 68, 147, 147, 122, 159, 196, 196, 159, 98, 98, 74, 12,
    0, 27, 24, 24, 37, 73, 86, 86, 184, 159, 159, 284, 358,
    0, 14, 24, 24, 12, 12, 24, 24, 12, 12, 12, 12, 12,
    0, 14, 24, 24, 12, 12, 24, 24, 12, 12, 12, 12, 12,
    0, 55, 24, 24, 61, 24, 12, 12, 24, 24, 24, 25, 62,
    13, 286, 147, 147, 220, 86, 49, 49, 24, 12, 12, 0, 0,
    0, 191, 86, 86, 122, 86, 24, 24, 24, 12, 12, 12, 12,
    0, 82, 37, 37, 98, 37, 12, 12, 12, 12, 12, 12, 12,
    53, 27, 24, 24, 49, 73, 24, 24, 73, 61, 61, 99, 123,
    13, 136, 220, 220, 61, 61, 196, 196, 98, 220, 220, 86, 99,
    40, 150, 184, 184, 61, 86, 159, 159, 86, 159, 159, 99, 123,
    80, 204, 98, 98, 122, 49, 24, 24, 24, 37, 37, 37, 86,
    0, 0, 24, 24, 12, 24, 61, 61, 24, 73, 73, 74, 86,
    133, 109, 37, 37, 37, 12, 12, 12, 12, 24, 24, 37, 62,
    279, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    226, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    226, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    173, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    173, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 68, 196, 196, 196, 196, 147, 147, 86, 49, 49, 49, 37,
    4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4,
    0, 14, 24, 24, 24, 24, 24, 24, 24, 24, 24, 12, 12,
]

TERMS = [
    "_height", "offensiveAwareness", "ballControl", "dribbling", "tightPossession",
    "lowPass", "loftedPass", "finishing", "setPieceTaking", "curl", "heading",
    "defensiveAwareness", "ballWinning", "aggression", "kickingPower", "speed",
    "acceleration", "physicalContact", "balance", "jump", "gkAwareness", "gkReach",
    "gkCatching", "gkClearing", "gkReflexes", "stamina", "_weakFoot",
    "defensiveEngagement",
]


def _excess(v):
    return v - 25 if v > 25 else 0


def _raw_score(position, height, weak_foot_accuracy, stats):
    col = POSITION_COLUMN.get(position)
    if col is None:
        return None
    values = dict(stats)
    values["_height"] = height - 111
    values["_weakFoot"] = (59 * weak_foot_accuracy) // 3 + 40
    return sum(WEIGHTS[row * 13 + col] * _excess(values[term]) for row, term in enumerate(TERMS))


def _js_round(x):
    return int(math.floor(x + 0.5))


def compute_rating_decimal(position, height, weak_foot_accuracy, stats):
    t = _raw_score(position, height, weak_foot_accuracy, stats)
    if t is None:
        return 70.0
    return _js_round(100 * max((t + 500) / 1000, 40)) / 100


def _boost_magnitude(boost):
    try:
        m = float(boost.get("magnitude"))
        if m > 0:
            return m
    except (TypeError, ValueError):
        pass
    best = 0
    for v in (boost.get("stats") or {}).values():
        try:
            best = max(best, float(v))
        except (TypeError, ValueError):
            pass
    return best


def _apply_boost(stats, boost):
    out = dict(stats)
    if boost and _boost_magnitude(boost) > 0:
        for key, val in (boost.get("stats") or {}).items():
            if val:
                out[key] = out.get(key, 0) + val
    return out


def displayed_stats(props, boosts=None):
    stats = dict(props["baseStats"])
    left_id = props.get("initialBoostLeftId") or 0
    right_id = props.get("initialBoostRightId") or 0
    if left_id > 1 or right_id > 0:
        if boosts is None:
            raise EfhubError("card has player boosts; boosts.json needed")
        left = next((b for b in boosts.get("left", []) if b.get("id") == left_id), None) if left_id > 1 else None
        every = boosts.get("left", []) + boosts.get("right", [])
        right = next((b for b in every if b.get("id") == right_id), None) if right_id > 0 else None
        stats = _apply_boost(_apply_boost(stats, left), right)
    return stats


def rating_from_props(props, boosts=None):
    return compute_rating_decimal(
        props["position"], props["height"], props["weakFootAccuracy"], displayed_stats(props, boosts)
    )


_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')


def _card_player(flight, card_id):
    idx = flight.find('{"player":{"id":"%d"' % int(card_id))
    if idx < 0:
        return {}
    try:
        obj, _ = json.JSONDecoder().raw_decode(flight, idx)
    except ValueError:
        return {}
    player = obj.get("player")
    return player if isinstance(player, dict) else {}


def club_name(team):
    if not isinstance(team, str):
        return ""
    team = team.strip()
    return "" if not team or team.startswith("$") or not any(c.isalpha() for c in team) else team


def flight(page):
    return "".join(json.loads(s) for s in _PUSH_RE.findall(page))


def parse_player_props(page, card_id=None):
    payload = flight(page)
    idx = payload.find('{"baseStats":')
    if idx < 0:
        raise EfhubError("player data not found in page")
    try:
        props, _ = json.JSONDecoder().raw_decode(payload, idx)
    except ValueError as e:
        raise EfhubError(f"player data unreadable: {e}") from e
    for key in ("baseStats", "position", "height", "weakFootAccuracy"):
        if key not in props:
            raise EfhubError(f"player data lacks {key}")
    if card_id is not None:
        player = _card_player(payload, card_id)
        ovr = player.get("overallRating")
        if "overallRating" not in props and isinstance(ovr, (int, float)):
            props["overallRating"] = int(ovr)
        props["club"] = club_name(player.get("team"))
        for key in ("age", "height", "weight", "weakFootUsage", "weakFootAccuracy"):
            if isinstance(player.get(key), (int, float)):
                props[f"player_{key}"] = int(player[key])
        if isinstance(player.get("preferredFoot"), str) and player["preferredFoot"].strip():
            props["player_foot"] = player["preferredFoot"].strip().lower()
        for key, name in (("gpValue", "player_gp"), ("levelCap", "player_cap")):
            if isinstance(player.get(key), (int, float)):
                props[name] = int(player[key])
    return props


def _pace():
    if REQUEST_LOG:
        wait_until(REQUEST_LOG[-1] + MIN_INTERVAL)


def _fetch(url, timeout=30, retries=1):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    for attempt in range(retries + 1):
        _pace()
        REQUEST_LOG.append(time.time())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise Blocked(f"HTTP {e.code} from {url}") from e
            raise EfhubError(f"HTTP {e.code} from {url}") from e
        except Exception as e:
            if attempt == retries:
                raise EfhubError(f"{type(e).__name__}: {e}") from e
    if "cf-chl" in text or "challenge-platform" in text:
        raise Blocked(f"challenge page from {url}")
    return text


_boosts = None


def get_boosts():
    global _boosts
    if _boosts is None:
        _boosts = json.loads(_fetch(BOOSTS_URL))
    return _boosts


def card_versions(card_id):
    payload = flight(_fetch(PLAYER_URL.format(id=int(card_id)), timeout=10, retries=0))
    player = _card_player(payload, card_id)
    if not player:
        raise EfhubError("card not found on its own page")
    match = re.search(r'"versions":(?=\[)', payload)
    try:
        versions = json.JSONDecoder().raw_decode(payload, match.end())[0] if match else []
    except ValueError:
        versions = []
    return [player, *versions]


def fetch_player_props(card_id):
    return parse_player_props(_fetch(PLAYER_URL.format(id=int(card_id))), card_id)


POSITION_ORDER = ["LWF", "CF", "SS", "RWF", "LMF", "AMF", "RMF", "CMF", "DMF",
                  "LB", "CB", "RB", "GK"]


def positions_from_props(props):
    main = props["position"]
    prof, semi = set(), set()
    for item in props.get("additionalPositions") or []:
        if not isinstance(item, dict):
            continue
        pos, fam = item.get("position"), item.get("familiarity")
        if pos not in POSITION_COLUMN or pos == main or not isinstance(fam, (int, float)):
            continue
        if fam >= 2:
            prof.add(pos)
        elif fam >= 1:
            semi.add(pos)
    semi -= prof
    order = lambda ps: sorted(ps, key=POSITION_ORDER.index)
    return [main] + order(prof), order(semi)


def _card_data(card_id):
    props = fetch_player_props(card_id)
    try:
        rating = rating_from_props(props)
    except EfhubError:
        rating = rating_from_props(props, get_boosts())
    ovr = props.get("overallRating")
    prof, semi = positions_from_props(props)
    identity = {"age": props.get("player_age"), "height": props.get("player_height"),
                "weight": props.get("player_weight"), "foot": props.get("player_foot"),
                "wf_usage": props.get("player_weakFootUsage"), "wf_acc": props.get("player_weakFootAccuracy"),
                "gp": props.get("player_gp"), "cap": props.get("player_cap")}
    return rating, (int(ovr) if isinstance(ovr, (int, float)) else None), prof, semi, props.get("club", ""), identity


_cache = None


def load_cache():
    global _cache
    if _cache is None:
        _cache = cachedb.efhub_all()
    return _cache


def list_change(entry, ovr=None, pos=None):
    if not entry:
        return []
    if "pesdb_pos" in entry or "pesdb_ovr" in entry:
        old_pos, old_ovr = entry.get("pesdb_pos"), entry.get("pesdb_ovr")
    else:
        old_pos, old_ovr = None, entry.get("ovr")
    changes = []
    if pos and old_pos and old_pos != pos:
        changes.append(f"position {old_pos} -> {pos}")
    if ovr is not None and old_ovr is not None and old_ovr != int(ovr):
        changes.append(f"OVR {old_ovr} -> {int(ovr)}")
    return changes


def _entry_due(entry, ovr, today, pos=None):
    if not entry or "rating" not in entry:
        return True
    main_position = (entry.get("prof") or [pos or entry.get("pesdb_pos")])[0]
    if main_position in ("LMF", "RMF") and entry.get("rating_rev") != WIDE_RATING_REVISION:
        return True
    known = entry.get("pesdb_ovr")
    if ovr is not None and (entry.get("ovr") if known is None else known) != int(ovr):
        return True
    if list_change(entry, ovr, pos):
        return True
    due = gamever.card_due(entry)
    if due is not None:
        return due
    try:
        age = (today - date.fromisoformat(entry.get("t", ""))).days
    except ValueError:
        return True
    return age >= TTL_DAYS


FINGERPRINT = ("age", "height", "weight", "foot", "wf_usage", "wf_acc")


class DataOnly(EfhubError):
    pass


def data_only(entry):
    return bool(entry) and entry.get("club") == "" and entry.get("gp") == 0 and entry.get("cap") == 1


def status_unknown(entry):
    return bool(entry) and entry.get("club") == "" and ("gp" not in entry or "cap" not in entry)


def has_positions(entry):
    return isinstance(entry.get("prof"), list) and isinstance(entry.get("semi"), list)


def cached_entry(card_id, ovr=None, refresh=False, need_positions=False, need_club=False, need_identity=False,
                 pos=None, need_fingerprint=False, need_status=False):
    key = str(int(card_id))
    cache = load_cache()
    today = date.today()
    entry = cache.get(key)
    changes = list_change(entry, ovr, pos)
    due = refresh or _entry_due(entry, ovr, today, pos)
    if not due and need_positions:
        due = not has_positions(entry)
    if not due and need_club:
        due = "club" not in entry
    if not due and need_identity:
        due = "age" not in entry or "height" not in entry
    if not due and need_fingerprint:
        due = "weight" not in entry
    if not due and need_status:
        due = status_unknown(entry)
    if due:
        rating, efhub_ovr, prof, semi, club, identity = _card_data(key)
        entry = {"rating": f"{rating:.2f}", "ovr": efhub_ovr, "t": today.isoformat(),
                 "prof": prof, "semi": semi, "club": club, **identity, "gv": gamever.tag()}
        if prof[0] in ("LMF", "RMF"):
            entry["rating_rev"] = WIDE_RATING_REVISION
        old = cache.get(key) or {}
        if pos or old.get("pesdb_pos"):
            entry["pesdb_pos"] = pos or old["pesdb_pos"]
        if ovr is not None or old.get("pesdb_ovr") is not None:
            entry["pesdb_ovr"] = int(ovr) if ovr is not None else old["pesdb_ovr"]
        cache[key] = entry
        cachedb.efhub_put(key, entry)
        if changes and PROGRESS:
            PROGRESS("efhub", f"card #{key} changed {' / '.join(changes)}: efHUB refreshed")
    return entry


def cached_club(card_id, ovr=None, refresh=False, pos=None):
    return cached_entry(card_id, ovr, refresh, need_positions=True, need_club=True, pos=pos)["club"]


def cached_identity(card_id, ovr=None, pos=None):
    entry = cached_entry(card_id, ovr, need_positions=True, need_club=True, need_identity=True, pos=pos)
    return entry.get("age"), entry.get("height")


def cached_fingerprint(card_id, ovr=None, pos=None, fetch=True):
    if not fetch:
        entry = load_cache().get(str(int(card_id)))
        if not entry or "weight" not in entry or _entry_due(entry, ovr, date.today(), pos):
            return None
    else:
        entry = cached_entry(card_id, ovr, need_positions=True, need_club=True, need_identity=True, pos=pos,
                             need_fingerprint=True)
    return {k: entry.get(k) for k in FINGERPRINT} | {"rating": float(entry["rating"]), "prof": list(entry["prof"]),
                                                     "semi": list(entry["semi"]), "club": entry.get("club")}


def format_positions(positions):
    return "[" + ", ".join(positions) + "]"


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        rating, _, prof, semi, club, _identity = _card_data(arg)
        print(arg, f"{rating:.2f}", format_positions(prof), format_positions(semi), club or "-")
