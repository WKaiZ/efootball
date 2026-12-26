import csv
import json
import os
import re
from collections import defaultdict
from datetime import date

import cardfetch
import efhub
import siteclubs
from common.files import read_optional_json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
DOCS_DIR = os.path.join(os.path.dirname(ROOT), "docs")
CACHE_PATH = os.path.join(DATA_DIR, "card_details.json")
BUILDS_PATH = os.path.join(DATA_DIR, "builds.csv")
LIMIT = int(os.environ.get("EFOOTBALL_SITE_DETAIL_LIMIT") or "23")
RECHECK_DAYS = int(os.environ.get("EFOOTBALL_SITE_DETAIL_TTL_DAYS") or "7")
TYPES = siteclubs.OTHER_CLUB_TYPES
ORDER = ["Epic", "BigTime", "Showtime", "Highlight", "Standard"]

STATS = [
    ("offensiveAwareness", "Attacking Awareness", "Attacking"), ("ballControl", "Ball Control", "Attacking"),
    ("dribbling", "Dribbling", "Attacking"), ("tightPossession", "Tight Possession", "Attacking"),
    ("lowPass", "Low Pass", "Attacking"), ("loftedPass", "Lofted Pass", "Attacking"),
    ("finishing", "Finishing", "Attacking"), ("heading", "Heading", "Attacking"),
    ("setPieceTaking", "Set Piece Taking", "Attacking"), ("curl", "Curl", "Attacking"),
    ("defensiveAwareness", "Defensive Awareness", "Defending"),
    ("defensiveEngagement", "Defensive Engagement", "Defending"), ("ballWinning", "Tackling", "Defending"),
    ("aggression", "Aggression", "Defending"), ("gkAwareness", "GK Awareness", "Goalkeeping"),
    ("gkCatching", "GK Catching", "Goalkeeping"), ("gkClearing", "GK Parrying", "Goalkeeping"),
    ("gkReflexes", "GK Reflexes", "Goalkeeping"), ("gkReach", "GK Reach", "Goalkeeping"),
    ("speed", "Speed", "Athleticism"), ("acceleration", "Acceleration", "Athleticism"),
    ("kickingPower", "Kicking Power", "Athleticism"), ("jump", "Jumping", "Athleticism"),
    ("physicalContact", "Physical Contact", "Athleticism"), ("balance", "Balance", "Athleticism"),
    ("stamina", "Stamina", "Athleticism"),
]
STAT_KEYS = [key for key, _, _ in STATS]

TRAINING = [
    ("shooting", "Shooting", ("finishing", "setPieceTaking", "curl")),
    ("passing", "Passing", ("lowPass", "loftedPass")),
    ("dribbling", "Dribbling", ("ballControl", "dribbling", "tightPossession")),
    ("dexterity", "Dexterity", ("offensiveAwareness", "acceleration", "balance")),
    ("lower_body", "Lower Body Strength", ("speed", "kickingPower", "stamina")),
    ("aerial", "Aerial Strength", ("heading", "jump", "physicalContact")),
    ("defending", "Defending", ("defensiveAwareness", "ballWinning", "aggression", "defensiveEngagement")),
    ("gk1", "GK 1", ("gkAwareness", "jump")),
    ("gk2", "GK 2", ("gkClearing", "gkReach")),
    ("gk3", "GK 3", ("gkCatching", "gkReflexes")),
]
TRAINING_KEYS = [key for key, _, _ in TRAINING]

BODY = [("armLength", "Arm Length"), ("shoulderWidth", "Shoulder Width"), ("neckLength", "Neck Length"),
        ("chestMeasurement", "Chest Measurement"), ("neckSize", "Neck Size"), ("shoulderHeight", "Shoulder Height"),
        ("legLength", "Leg Length"), ("thighSize", "Thigh Size"), ("waistSize", "Waist Size"),
        ("armSize", "Arm Size"), ("calfSize", "Calf Size")]
PHYSICS = [("legCoverageRadius", "Leg Coverage Radius", 150, 200), ("armCoverageRadius", "Arm Coverage Radius", 137, 187),
           ("jumpingHeight", "Jumping Height", 235, 290), ("torsoCollision", "Torso Collision", 44, 57),
           ("dribbleHeight", "Leg Length Based Height", 155, 210)]

WEAK_FOOT_USAGE = ("Almost never", "Rarely", "Occasionally", "Regularly")
WEAK_FOOT_ACCURACY = ("Low", "Medium", "High", "Very high")
FORM = ("Inconsistent", "Standard", "Unwavering")
INJURY_RESISTANCE = ("Low", "Medium", "High")

SKILL_NAMES = {
    "crossOverTurn": "Chop Turn", "cutBehindTurn": "Cut Behind & Turn", "stepOnSkillControl": "Sole Control",
    "headingSkill": "Heading", "longRangeDrive": "Long-range Curler", "longRangeShooting": "Long-range Shooting",
    "risingShots": "Rising Shot", "hellTrick": "Heel Trick", "firstTimeShot": "First-time Shot",
    "oneTouchPass": "One-touch Pass", "acrobaticClear": "Acrobatic Clearance", "superSub": "Super-sub",
    "earlyCross": "Early Crosser",
}
SHOWN = ("height", "weight", "age", "foot", "usage", "accuracy", "form", "injury", "styles", "skills", "ai",
         "body", "physics", "pack")
CARD_RE = re.compile(r"player_cards/(\d+)")
SKILLS_RE = re.compile(r'"playerSkills":(\[[^\]]*\])')
MAX_LEVEL = 25
LEVEL_CAP_GUESSES = 61
TRAINING_GAP = 3.0


def card_in(url):
    m = CARD_RE.search(url or "")
    return m[1] if m else None


def points(level_cap):
    return max(0, (level_cap - 1) * 2)


def cost(level):
    return sum(-(-n // 4) for n in range(1, level + 1))


def trained(stats, levels):
    out = dict(stats)
    for (_, _, affected), level in zip(TRAINING, levels):
        for stat in affected if level else ():
            out[stat] = min(99, out[stat] + level)
    return out


def rate(entry, stats, pos=None):
    return efhub.compute_rating_decimal(pos or entry["pos"], entry["height"], entry["wf"], stats)


def max_levels(entry):
    column, size = efhub.POSITION_COLUMN[entry["pos"]], len(efhub.POSITION_COLUMN)
    weight = {term: efhub.WEIGHTS[row * size + column] for row, term in enumerate(efhub.TERMS)}
    stats, levels, left = dict(zip(STAT_KEYS, entry["stats"])), [0] * len(TRAINING), points(entry["cap"])
    for rank in range(len(TRAINING)):
        while left > 0:
            gains = [0 if level >= MAX_LEVEL else
                     sum(weight[s] for s in affected if stats[s] < 99) / (cost(level + 1) - cost(level))
                     for (_, _, affected), level in zip(TRAINING, levels)]
            best = sorted(range(len(TRAINING)), key=lambda i: -gains[i])[rank]
            price = cost(levels[best] + 1) - cost(levels[best])
            if gains[best] <= 0 or left < price:
                break
            levels[best] += 1
            left -= price
            for stat in TRAINING[best][2]:
                stats[stat] = min(99, stats[stat] + 1)
    return levels


def _untrained(entry):
    return dict(zip(STAT_KEYS, entry["stats"]))


def default_rating(entry):
    return rate(entry, trained(_untrained(entry), max_levels(entry)))


def levels_for(entry, rating, known, kind):
    def gives_rating(levels):
        return abs(rate(entry, trained(_untrained(entry), levels)) - rating) < 0.005

    options = [[0] * len(TRAINING)] if kind == "Standard" else [*known, max_levels(entry)]
    found = next(filter(gives_rating, options), None)
    if found is None and kind != "Standard" and entry["cap"] <= 1 and rating - default_rating(entry) >= TRAINING_GAP:
        guesses = (max_levels({**entry, "cap": cap}) for cap in range(2, LEVEL_CAP_GUESSES))
        found = next(filter(gives_rating, guesses), None)
    return found


def skill_name(key):
    if key in SKILL_NAMES:
        return SKILL_NAMES[key]
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key)
    return re.sub(r"^Gk\b", "GK", words[:1].upper() + words[1:])


def _word(value):
    return value if isinstance(value, str) and value and not value.startswith("$") else ""


def _pick(names, value):
    return names[value] if isinstance(value, int) and 0 <= value < len(names) else ""


def booster(boost_id, boosts):
    if not boost_id or boost_id == 1:
        return None
    found = next((b for b in boosts["left"] + boosts["right"] if b["id"] == boost_id), None)
    if not found:
        raise efhub.EfhubError(f"booster {boost_id} is not in efHUB's list")
    kind = "conditional" if found.get("conditional") else "variable" if found.get("variable") else ""
    return [found["name"].strip(), {k: v for k, v in found["stats"].items() if v}, kind]


def parse(page, card_id, boosts):
    props = efhub.parse_player_props(page, card_id)
    flight = siteclubs._flight(page)
    player = efhub._card_player(flight, card_id)
    skills = SKILLS_RE.search(flight)
    model = player.get("playerModel") or {}
    if not player or not skills:
        raise efhub.EfhubError("card details not found on its own page")
    prof, semi = efhub.positions_from_props(props)
    chosen = [booster(props.get(k), boosts) for k in ("initialBoostLeftId", "initialBoostRightId")]
    return {
        "name": player["name"], "pos": props["position"], "prof": prof[1:], "semi": semi,
        "ovr": player.get("overallRating"), "cap": props.get("initialLevelCap") or player.get("levelCap") or 1,
        "stats": [props["baseStats"][key] for key in STAT_KEYS],
        "height": props["height"], "weight": player.get("weight"), "age": player.get("age"),
        "foot": _word(player.get("preferredFoot")), "wf": props["weakFootAccuracy"],
        "usage": _pick(WEAK_FOOT_USAGE, player.get("weakFootUsage")),
        "accuracy": _pick(WEAK_FOOT_ACCURACY, props["weakFootAccuracy"]),
        "form": _pick(FORM, player.get("form")),
        "injury": _pick(INJURY_RESISTANCE, player.get("injuryResistance")),
        "styles": [s for s in (_word(props.get("playingStyle")), _word(props.get("playingStyleDefensive"))) if s],
        "phaseStyles": [_word(props.get("playingStyle")), _word(props.get("playingStyleDefensive"))],
        "skills": [skill_name(s) for s in json.loads(skills[1])],
        "ai": [skill_name(s) for s in player.get("comSkills") or []],
        "boosters": [b for b in chosen if b],
        "body": [model.get(key) for key, _ in BODY], "physics": [model.get(key) for key, *_ in PHYSICS],
    }


def load(path=CACHE_PATH):
    return read_optional_json(path)


def save(cache, path=CACHE_PATH):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(k)}: {json.dumps(cache[k], ensure_ascii=False, separators=(',', ':'))}"
                                   for k in sorted(cache, key=int)) + "\n}\n")
    os.replace(tmp, path)


def has_full_details(entry):
    return bool(entry and "stats" in entry)


def due(rows, cache, today):
    def outdated(entry, rating, kind):
        if (today - date.fromisoformat(entry["t"])).days < RECHECK_DAYS:
            return False
        return entry["cap"] <= 1 if kind in TYPES else kind == "Standard" and levels_for(entry, rating, [], kind) is None

    found = {}
    for card, rating, kind in sorted(rows, key=lambda row: (ORDER.index(row[2]), -row[1])):
        if "cap" not in cache.get(card, {}) or outdated(cache[card], rating, kind):
            found.setdefault(card, kind)
    return list(found.items())


def refresh(rows, today, log, limit=LIMIT, path=CACHE_PATH):
    cache = load(path)
    queue = due(rows, cache, today)
    log(f"Card details: {len(queue)} card(s) to read, {min(limit, len(queue))} of them now.")
    done = 0
    for card, kind in queue[:limit]:
        try:
            entry = parse(efhub._fetch(efhub.PLAYER_URL.format(id=card)), card, efhub.get_boosts())
            pack = "" if kind == "Standard" else (cache.get(card) or {}).get("pack")
            if pack is None:
                cardfetch._pace(cardfetch.LIST_MIN_INTERVAL)
                pack = siteclubs.parse_pack(cardfetch._fetch(siteclubs.CARD_PAGE.format(id=card)))
        except (efhub.Blocked, cardfetch.Unavailable) as e:
            log(f"Card details: stopped ({e}). The rest are read next time.")
            break
        except (efhub.EfhubError, KeyError, TypeError, ValueError) as e:
            log(f"  fail card #{card}: {type(e).__name__}: {e}")
            continue
        cache[card] = {**entry, "pack": pack, "t": today.isoformat()}
        done += 1
        log(f"  ok   {kind} {entry['name']} ({entry['pos']}, card #{card})")
    if done:
        save(cache, path)
    return cache


def _rows(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _levels(row):
    return [int(row[key]) for key in TRAINING_KEYS]


def same_card(entry):
    return entry["pos"], entry["height"], points(entry["cap"]), *entry["stats"]


def builds(cache, path=BUILDS_PATH):
    found = defaultdict(list)
    for row in _rows(path):
        if has_full_details(cache.get(row["card_id"])):
            known = found[same_card(cache[row["card_id"]])]
            if _levels(row) not in known:
                known.append(_levels(row))
    return found


def _result(entry, levels):
    base = _untrained(entry)
    plain = trained(base, levels or [0] * len(TRAINING))
    boost = {key: sum(stats.get(key, 0) for _, stats, _ in entry["boosters"]) for key in STAT_KEYS}
    out = {"stats": [[plain[key] + boost[key], boost[key]] for key in STAT_KEYS]}
    if any(kind for _, _, kind in entry["boosters"]):
        out["kickoffBoosts"] = [sum(stats.get(key, 0) for _, stats, kind in entry["boosters"] if not kind)
                                for key in STAT_KEYS]
    if levels is not None:
        out.update({
            "rating": rate(entry, plain), "boosted": rate(entry, {key: plain[key] + boost[key] for key in STAT_KEYS}),
            "zones": {pos: int(rate(entry, plain, pos)) for pos in efhub.POSITION_COLUMN},
        })
    if levels and any(levels):
        used = sum(map(cost, levels))
        out.update({"levels": levels, "points": [used, max(used, points(entry["cap"]))]})
    return out


def key(card, rating):
    return f"{card}/{rating:.2f}"


def published(rows, cache):
    known, cards = builds(cache), {}
    for card, rating, kind in sorted(set(rows), key=lambda row: (int(row[0]), row[1])):
        entry = cache.get(card)
        if has_full_details(entry):
            levels = levels_for(entry, rating, known.get(same_card(entry), []), kind)
            default_build = levels is None and entry.get("bulk") and kind != "Standard" and entry["cap"] > 1
            if default_build:
                levels = max_levels(entry)
            cards[key(card, rating)] = {**{name: entry[name] for name in SHOWN}, **_result(entry, levels)}
            if default_build and any(levels):
                cards[key(card, rating)]["defaultBuild"] = True
    return {"statKeys": STAT_KEYS, "stats": [[label, group] for _, label, group in STATS], "training": [label for _, label, _ in TRAINING],
            "body": [label for _, label in BODY], "physics": [[label, *span] for _, label, *span in PHYSICS],
            "cards": cards}


def site_cards(docs=DOCS_DIR):
    def read(name):
        with open(os.path.join(docs, name), encoding="utf-8") as f:
            return json.load(f)["countries"]

    rows = [(card_in(row[6]), row[1], row[2])
            for players in read("players.json").values() for player in players for row in player["rows"]]
    rows += [(card_in(player["card"]), player["rating"], player["card_type"])
             for country in read("squads.json") for player in country.get("dropouts") or []]
    return [row for row in rows if row[0]]


def publish(rows, cache, docs=DOCS_DIR):
    with open(os.path.join(docs, "cards.json"), "w", encoding="utf-8") as f:
        json.dump(published(rows, cache), f, ensure_ascii=False, separators=(",", ":"))
