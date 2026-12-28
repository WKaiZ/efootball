from collections import defaultdict

import cachedb
import carddetails
from common import nations, squadfile
from common.files import write_atomic

ACTIVE_STATES = {"CURRENT_NATIONAL_PLAYER", "RECENT_NATIONAL_PLAYER"}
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


def captain(starters, records):
    known = [(p, *records[p["name"]]) for p in starters if p["name"] in records]
    marked = [entry for entry in known if entry[2]]
    capped = marked or [entry for entry in known if entry[1] > 0]
    if not capped:
        return None, "No senior caps on Transfermarkt"
    player, caps, _marked, _born = min(capped, key=lambda entry: (
        -entry[1], entry[3] or "9999", -entry[0]["rating"], entry[0]["name"]))
    basis = f"{caps} senior caps on Transfermarkt"
    return player["name"], f"National team captain, {basis}" if marked else basis


def caps_context():
    return cachedb.all_entries("tm_nation"), cachedb.all_entries("tm_career")


def starter_groups(country):
    groups = defaultdict(list)
    for player in country["players"]:
        if player["section"] == "starters":
            groups[player["squad"]].append(player)
    return groups


def senior_records(country, inputs):
    nation_teams, careers = inputs
    team = (nation_teams.get(country["id"]) or {}).get("id")
    records = {}
    for player in country["players"]:
        career = careers.get((player.get("tm") or "").rsplit("/", 1)[-1])
        if team and career and player["section"] == "starters":
            rows = [row for row in career["clubs"] if str(row.get("club_id")) == str(team)]
            records[player["name"]] = (max((row.get("games") or 0 for row in rows), default=0),
                                       any(row.get("captain") and row.get("state") in ACTIVE_STATES for row in rows), career.get("born"))
    return records


def tactic_lines(country, squad):
    manager = country.get("managers", {}).get(squad) or {}
    tactics = country.get("tactics", {}).get(squad) or {}
    links = manager.get("linkUps") or manager.get("links") or ()
    playstyle = f"{manager['playstyle']} {manager['proficiency']}" if manager else "none"
    return [("MANAGER", manager.get("name") or "none"), ("PLAYSTYLE", playstyle),
            ("CAPTAIN", tactics.get("captain") or "none"),
            *([("LINK-UP", f"{link['name']}: {link['center'] or 'none'} → {link['key'] or 'none'}") for link in links]
              or [("LINK-UP", "none")])]


def save_to_squad_files(countries, path_of=nations.squad_path):
    for country in countries:
        path = path_of(country["id"])
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        rows, tactics = squadfile.parse(text), squadfile.tactics(text)
        published = {squad: sorted((p["name"], p["slot"]) for p in starters)
                     for squad, starters in starter_groups(country).items()}
        for squad in dict.fromkeys(row["squad"] for row in rows):
            drafted = sorted((row["player"], row["slot"]) for row in rows
                             if row["squad"] == squad and row["section"] == "starters" and row["player"])
            if drafted == published.get(squad, []):
                tactics[squad] = tactic_lines(country, squad)
        updated = squadfile.dump(rows, tactics)
        if updated != text:
            write_atomic(path, updated)


def attach(country, details, inputs):
    records = senior_records(country, inputs)
    result = {}
    for squad, starters in starter_groups(country).items():
        name, basis = captain(starters, records)
        result[squad] = {"captain": name, "captainBasis": basis,
                         "attackBase": attack_base(starters), "attackSides": attack_sides(starters, details)}
    country["tactics"] = result
