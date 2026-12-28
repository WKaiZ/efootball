import argparse
import html
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import carddetails
import efhub
import gamever
import defensive_formation
import squad_tactics
from common.files import read_optional_json, write_atomic, write_json

CACHE_PATH = ROOT / "data" / "manager_cards.json"
RELEASES_PATH = ROOT / "data" / "manager_releases.json"
SQUADS_PATH = ROOT.parent / "docs" / "squads.json"
SITE = "https://efhub.com"
PLAYSTYLES = (
    ("quickCounter", "Quick Counter"),
    ("overload", "Overload"),
    ("possessionGame", "Possession Game"),
    ("longBallCounter", "Long Ball Counter"),
    ("longBall", "Long Ball"),
    ("outWide", "Out Wide"),
)
FIRST_LINK_UP_CARD_ID = 17601044514701
EXCLUDED_MANAGER_IDS = {"17609374406360"}
MANAGER_URL = re.compile(r"https://efhub\.com/managers/(\d+)</loc>")
COACH = re.compile(r'"coach":\s*(\{"id":\d+,)')
TEXT = re.compile(r'<(?:p|span)\b[^>]*>([^<>]+)</(?:p|span)>')
POSITIONS = set(efhub.POSITION_ORDER)


def parse_manager(page, card_id):
    payload = efhub.flight(page)
    match = COACH.search(payload)
    if not match:
        raise ValueError("manager data is missing")
    coach, _ = json.JSONDecoder().raw_decode(payload[match.start(1):])
    if str(coach["id"]) != card_id:
        raise ValueError("manager ID does not match")
    rules = [coach[key] for key in ("linkup", "linkup2") if coach.get(key)]
    if not rules:
        return None

    section = page.split(">Link-up</h2>", 1)[1].split("<svg", 1)[0]
    labels = [html.unescape(label).strip() for label in TEXT.findall(section)]
    links = []
    for rule in rules:
        name = rule["name"]
        start = labels.index(name)
        center, center_style = labels[start + 1:start + 3]
        key_index = labels.index("Key Man", start + 3)
        center_slots = labels[start + 3:key_index]
        key_style = labels[key_index + 1]
        key_slots = labels[key_index + 2:key_index + 2 + len(rule["keyManPositions"])]
        if (center != "Center Piece" or len(center_slots) != len(rule["centerPiecePositions"])
                or len(key_slots) != len(rule["keyManPositions"])
                or not set(center_slots + key_slots) <= POSITIONS):
            raise ValueError(f"invalid roles for {name}")
        link = {"name": name, "center": [center_style, center_slots], "key": [key_style, key_slots]}
        if rule.get("defensive"):
            link["defensive"] = True
        links.append(link)
    booster_sections = page.split(">Manager Booster</h2>", 1)
    boosters = {}
    if len(booster_sections) == 2:
        stat_names = {label: key for key, label, _ in carddetails.STATS}
        section = booster_sections[1].split("</section>", 1)[0]
        for label in TEXT.findall(section):
            match = re.fullmatch(r"(.+?)\s*\+(\d+)", html.unescape(label).strip())
            if match and match[1] in stat_names:
                boosters[stat_names[match[1]]] = int(match[2])
    return {"name": coach.get("accentedName") or coach["name"], "boosters": boosters,
            "proficiency": {key: coach["skills"][key] for key, _ in PLAYSTYLES},
            "links": links}


def save_catalog(path, cache):
    write_atomic(path, json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def refresh(limit, cache_path=CACHE_PATH, fetch=efhub._fetch, log=print, now=None):
    cache_path = Path(cache_path)
    cache = read_optional_json(cache_path)
    state_path = cache_path.with_name(f"{cache_path.stem}_refresh.json")
    week = date.fromtimestamp(gamever.weekly_cutoff(now)).isoformat()
    if cache and read_optional_json(state_path).get("week") == week:
        log(f"Using the cached manager catalog for the week of {week}.")
        return cache
    log("Reading the eFHUB manager sitemap.")
    try:
        sitemap_ids = set(MANAGER_URL.findall(fetch(f"{SITE}/sitemap.xml")))
        if not sitemap_ids:
            raise ValueError("no manager URLs in sitemap")
    except (efhub.EfhubError, ValueError) as exc:
        log(f"Manager discovery unavailable: {exc}")
        return cache

    ids = {card_id for card_id in sitemap_ids - EXCLUDED_MANAGER_IDS if int(card_id) >= FIRST_LINK_UP_CARD_ID}
    log(f"Found {len(ids)} manager cards from the Link-Up era in the sitemap.")
    required = {key for key, _ in PLAYSTYLES}
    pending = sorted((card_id for card_id in ids if card_id not in cache
                      or (cache[card_id] and (not required <= cache[card_id]["proficiency"].keys()
                          or "boosters" not in cache[card_id]))),
                     key=int, reverse=True)
    batch = pending[:limit]
    for index, card_id in enumerate(batch, start=1):
        log(f"Checking eFHUB manager {index}/{len(batch)}: {card_id}")
        try:
            cache[card_id] = parse_manager(fetch(f"{SITE}/managers/{card_id}"), card_id)
        except efhub.Blocked:
            log(f"eFHUB blocked manager requests at card {card_id}")
            break
        except (efhub.EfhubError, ValueError, KeyError, IndexError, TypeError) as exc:
            log(f"Could not read manager {card_id}: {exc}")
        if index % 25 == 0:
            save_catalog(cache_path, cache)
            log(f"Link-Up-era manager cards checked: {len(ids & cache.keys())}/{len(ids)}")
    if cache:
        save_catalog(cache_path, cache)
        write_atomic(state_path, json.dumps({"week": week}) + "\n")
    log(f"Link-Up-era manager cards checked: {len(ids & cache.keys())}/{len(ids)}")
    return cache


def refresh_starter_details(countries, details, limit):
    missing = []
    seen = set()
    for country in countries:
        for player in country["players"]:
            card = carddetails.card_in(player.get("card"))
            if (player["section"] == "starters" and card and card not in seen
                    and not carddetails.has_full_details(details.get(card))):
                missing.append((card, player["rating"], player["card_type"]))
                seen.add(card)
    return carddetails.refresh(missing, date.today(), print, limit) if missing else details


def style_key(style):
    words = re.sub(r"[^a-z0-9]", "", style.lower())
    return {
        "offensivewingback": "attackingfullback",
        "thedestroyer": "destroyer",
    }.get(words, words)


def can_link(rule, center_slot, key_slot):
    if not rule["name"].startswith("Diagonal Long Pass"):
        return True
    return not {center_slot[0], key_slot[0]} <= {"L", "R"} or center_slot[0] != key_slot[0]


def link_up(rule, starters):
    (center_style, center_slots), (key_style, key_slots) = rule["center"], rule["key"]
    center_style, key_style = style_key(center_style), style_key(key_style)
    centers = [(name, slot) for name, slot, styles in starters if slot in center_slots and center_style in styles]
    keys = [(name, slot) for name, slot, styles in starters if slot in key_slots and key_style in styles]
    center = centers[0][0] if centers else None
    pair = next(((name, key) for name, slot in centers for key, key_slot in keys
                 if name != key and can_link(rule, slot, key_slot)),
                (center, None if center else next((name for name, _ in keys), None)))
    return {"name": rule["name"], "center": pair[0], "key": pair[1]}


def active_links(manager, starters):
    links = [link_up(rule, starters) for rule in manager["links"]]
    return [link for link in links if link["center"] and link["key"]]


def recommend(starters, managers, defensive_links=None):
    if not starters or not managers:
        return None
    best, best_score = None, None
    for card_id, manager in managers:
        found = [*({**link, "defensive": True} for link in (defensive_links or {}).get(card_id, ())),
                 *(link_up(rule, starters) for rule in manager["links"])]
        links = [link for link in found if link["center"] and link["key"]]
        filled = sum(bool(link["center"]) + bool(link["key"]) for link in found) / 2
        index, (playstyle, label) = max(enumerate(PLAYSTYLES),
                                        key=lambda item: manager["proficiency"].get(item[1][0], -1))
        proficiency = manager["proficiency"][playstyle]
        score = (filled, len(links), proficiency, -index, int(card_id))
        if best_score is None or score > best_score:
            best_score = score
            best = {"id": card_id, "name": manager["name"], "playstyle": label,
                    "proficiency": proficiency, "links": links, "boosters": manager.get("boosters", {})}
    return best


def defensive_rule(rule):
    return rule.get("defensive", rule["name"].startswith("2-Man Press"))


def in_game(catalog, releases, now=None):
    week = date.fromtimestamp(gamever.weekly_cutoff(now)).isoformat()
    return {card_id: data for card_id, data in catalog.items() if releases.get(card_id, "") <= week}


def attach_recommendations(countries, details, catalog):
    managers = [(card_id, {**data, "links": [rule for rule in data["links"] if not defensive_rule(rule)]})
                for card_id, data in catalog.items() if data]
    defensive_rules = {card_id: rules for card_id, data in catalog.items() if data
                       if (rules := [rule for rule in data["links"] if defensive_rule(rule)])}
    caps_inputs = squad_tactics.caps_context()
    for country in countries:
        starters, unresolved = {}, Counter()
        for player in country["players"]:
            if player["section"] != "starters":
                continue
            card_id = carddetails.card_in(player.get("card"))
            card = details.get(card_id, {})
            card_styles = card.get("styles")
            phases = card.get("phaseStyles")
            if phases is not None:
                card_styles = [phases[0]] if phases and phases[0] else []
            squad = player["squad"]
            if card_styles is None:
                unresolved[squad] += 1
            normalized = {style_key(style) for style in card_styles or []}
            starters.setdefault(squad, []).append((player["name"], player["slot"], normalized))
        squad_tactics.attach(country, details, caps_inputs)
        pool = defensive_formation.position_pool(country["id"])
        groups = squad_tactics.starter_groups(country)
        recommendations = {}
        for squad, lineup in starters.items():
            tactics = country["tactics"][squad]
            roles = (defensive_formation.lineup(groups[squad], tactics["attackSides"], details, pool, style_key)
                     if len(groups[squad]) == 11 else {})

            def defend(rules):
                return defensive_formation.recommend(
                    roles, lambda mapped: active_links({"links": rules}, mapped), tactics["attackBase"])

            defenses = {card_id: defense for card_id, rules in defensive_rules.items() if (defense := defend(rules))}
            manager = recommend(lineup, managers, {card_id: defense["links"] for card_id, defense in defenses.items()})
            defense = defenses.get(manager["id"]) if manager else None
            defense = defense or defend([])
            if defense:
                tactics["defense"] = defense
            if not manager:
                continue
            styles = {role[0]: {role[3]} for role in roles.values()}
            mapped = [(p["name"], p["slot"], styles[p["name"]]) for p in defense["players"]] if defense else []
            recommendations[squad] = {**manager, "unknownStarters": unresolved[squad],
                                      "linkUps": [link_up(rule, mapped if defensive_rule(rule) else lineup)
                                                  for rule in catalog[manager["id"]]["links"]]}
        country["managers"] = recommendations


def publish(squads_path=SQUADS_PATH, cache_path=CACHE_PATH, style_limit=0, nations=()):
    data = read_optional_json(squads_path)
    countries = [c for c in data["countries"] if not nations or c["id"] in nations]
    details = carddetails.load()
    if style_limit:
        print("Checking for missing starter card details.")
        updated = refresh_starter_details(countries, details, style_limit)
        if updated != details:
            carddetails.publish(carddetails.site_cards(), updated)
        details = updated
    print("Recalculating squad managers and formations.")
    attach_recommendations(countries, details, in_game(read_optional_json(cache_path), read_optional_json(RELEASES_PATH)))
    write_json(squads_path, data)
    print(f"Updated recommendations for {len(countries)} nation(s).")
    return countries


def main():
    parser = argparse.ArgumentParser(description='Refresh eFHUB manager cards and recommend one for each published squad.')
    parser.add_argument("--refresh", type=int, metavar="LIMIT", help="check this many new manager cards when the weekly catalog cache expires")
    parser.add_argument("--starter-details", "--starter-styles", dest="starter_details", type=int, default=0,
                        help="read full details for up to this many starter cards")
    parser.add_argument("--catalog-only", action="store_true", help="skip updating the published squads")
    parser.add_argument("nations", nargs="*", help="nations to update (default: all)")
    args = parser.parse_args()
    if args.refresh:
        refresh(args.refresh)
    if not args.catalog_only:
        squad_tactics.save_to_squad_files(publish(style_limit=args.starter_details, nations=args.nations))


if __name__ == "__main__":
    main()
