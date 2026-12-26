from collections import defaultdict
from pathlib import Path

import cachedb
import carddetails
from common.files import read_optional_json

CAPS_PATH = Path(__file__).resolve().parents[1] / "data" / "national_caps.json"
FOOT_USAGE = {"almost never": 0, "rarely": 1, "occasionally": 2, "regularly": 3}
FOOT_ACCURACY = {"low": 0, "medium": 1, "high": 2, "very high": 3}


def dominant(card):
    return (card.get("foot") or "").casefold().split(" ")[0]


def weak_foot(card):
    usage = FOOT_USAGE.get((card.get("usage") or "").casefold())
    accuracy = FOOT_ACCURACY.get((card.get("accuracy") or "").casefold(), card.get("wf"))
    return usage + accuracy if usage is not None and accuracy is not None else None


def left_right(pair, details):
    first, second = pair
    first_card, second_card = (details.get(carddetails.card_in(p.get("card")), {}) for p in pair)
    left, right = dominant(first_card), dominant(second_card)
    if left == "right" and right == "left":
        return second, first
    if left == right and left in {"left", "right"}:
        first_weak, second_weak = weak_foot(first_card), weak_foot(second_card)
        if first_weak is not None and second_weak is not None and first_weak != second_weak:
            weaker_first = first_weak < second_weak
            if weaker_first != (left == "left"):
                return second, first
    return first, second


def attack_sides(starters, details):
    result = {}
    for slots in ({"CB"}, {"CMF", "DMF"}):
        pair = [p for p in starters if p["slot"] in slots]
        if len(pair) == 2:
            left, right = left_right(pair, details)
            result.update({left["name"]: "left", right["name"]: "right"})
    return result


def attack_base(starters):
    slots = {p["slot"] for p in starters}
    return "4-2-3-1" if {"LMF", "RMF"} <= slots else "4-2-1-3"


def captain(starters, caps):
    verified = [p for p in starters if caps.get(p["name"], 0) > 0]
    if verified:
        player = max(verified, key=lambda p: (caps[p["name"]], p["rating"], p["name"]))
        return player["name"], f"{caps[player['name']]} known senior caps"
    return None, "No verified senior caps"


def caps_context():
    return (read_optional_json(CAPS_PATH), cachedb.all_entries("tm_nation"), cachedb.all_entries("tm_career"))


def starter_groups(country):
    groups = defaultdict(list)
    for player in country["players"]:
        if player["section"] == "starters":
            groups[player["squad"]].append(player)
    return groups


def senior_caps(country, inputs):
    records, nations, careers = inputs
    country_id = country["id"]
    record = records.get(country_id, {})
    team = nations.get(country_id, {}).get("id")
    caps = {}
    for player in country["players"]:
        if player["section"] != "starters":
            continue
        pid = (player.get("tm") or "").rsplit("/", 1)[-1]
        career = careers.get(pid, {})
        local = [row["games"] for row in career.get("clubs", [])
                 if team and str(row.get("club_id")) == str(team) and isinstance(row.get("games"), int)]
        saved = record.get(pid)
        if isinstance(saved, list) and isinstance(saved[0], int):
            caps[player["name"]] = max(local) if local and career.get("t", "") > saved[1] else saved[0]
        elif local:
            caps[player["name"]] = max([*local, saved] if isinstance(saved, int) else local)
        elif isinstance(saved, int):
            caps[player["name"]] = saved
    return caps


def attach(country, details, inputs):
    caps = senior_caps(country, inputs)
    result = {}
    for squad, starters in starter_groups(country).items():
        name, basis = captain(starters, caps)
        result[squad] = {"captain": name, "captainBasis": basis,
                         "attackBase": attack_base(starters), "attackSides": attack_sides(starters, details)}
    country["tactics"] = result
