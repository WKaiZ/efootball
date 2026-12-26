from pathlib import Path

import carddetails
from common import nations, playerfile
from common.files import read_optional_json

PRESETS = read_optional_json(Path(__file__).resolve().parents[1] / "data" / "defensive_presets.json")
BACK_FOUR = "GK RCB LCB RB LB"
BACK_FIVE = "GK LCB RCB LB RB LW"
SLOT_MAP = {
    "4-3-3": f"{BACK_FOUR} Q MR ML RW LW F",
    "4-3-2-1": f"{BACK_FOUR} Q MR ML RW LW F",
    "4-3-1-2": f"{BACK_FOUR} Q MR ML RW F LW",
    "4-2-3-1": f"{BACK_FOUR} PR PL RW LW A F",
    "4-2-1-3": f"{BACK_FOUR} PR PL A RW LW F",
    "4-1-4-1": f"{BACK_FOUR} Q MR ML RW LW F",
    "4-1-2-3": f"{BACK_FOUR} Q A P RW LW F",
    "3-2-4-1": "GK LCB RCB LB PR PL RB LW RW A F",
    "3-2-3-2": "GK LCB RCB LB PR PL RB LW A RW F",
    "3-1-4-2": "GK LCB RCB LB Q MR ML RB LW RW F",
    "5-3-2": f"{BACK_FIVE} Q A P RW F",
    "5-2-2-1": "GK RCB PR LCB RB LB A PL RW LW F",
    "5-2-1-2": f"{BACK_FIVE} PR PL A RW F",
    "4-4-2": f"{BACK_FOUR} PR PL RW LW A F",
    "3-4-3": "GK PL RCB LCB PR A RB LB RW LW F",
}
SLOT_MAP_4231 = {
    "4-2-1-3": f"{BACK_FOUR} PR PL A RW LW F",
    "4-3-3": f"{BACK_FOUR} PR A PL RW LW F",
    "4-3-2-1": f"{BACK_FOUR} PR RW LW A PL F",
    "3-4-3": "GK RCB PR LCB A PL RB LB RW LW F",
    "3-2-4-1": "GK LCB RCB LB PR PL RB LW RW A F",
    "3-2-3-2": "GK LCB RCB LB RW PR RB LW PL A F",
    "5-3-2": f"{BACK_FIVE} PR RW PL A F",
    "5-2-2-1": "GK PL RCB LCB RB LB PR A RW LW F",
    "5-2-1-2": f"{BACK_FIVE} RW PR PL A F",
}
DEFAULT_WINGER = {"LMF": "LWF", "RMF": "RWF"}
ROLE = {"GK": "GK", "LB": "LB", "RB": "RB", "LWB": "LB", "RWB": "RB",
        "LWF": "LW", "LMF": "LW", "RWF": "RW", "RMF": "RW", "AMF": "A", "CF": "F"}


def card_key(player, position):
    return player["name"], position, player.get("card_type", "Standard"), round(float(player["rating"]), 2)


def position_pool(country_id):
    path = nations.players_path(country_id)
    return {card_key(row, row["position"]): set(row["proficient_positions"].split(","))
            for row in playerfile.read(path)} if path.is_file() else {}


def lineup(starters, sides, details, pool, normalize):
    roles = {}
    has_cf = any(player["slot"] == "CF" for player in starters)
    for player in starters:
        name, attack, main = player["name"], player["slot"], player["pos"]
        card = details.get(carddetails.card_in(player.get("card")), {})
        positions = {main, card.get("pos"), *(card.get("prof") or []),
                     *pool.get(card_key(player, main), ())}
        phases = card.get("phaseStyles") or []
        style = phases[1] if len(phases) > 1 else next(iter(card.get("styles") or []), "")
        entry = name, attack, positions, normalize(style or "")
        side = sides.get(name)
        if attack == "CB":
            role = {"left": "LCB", "right": "RCB"}.get(side)
        elif attack in {"CMF", "DMF"}:
            role = {"left": "PL", "right": "PR"}.get(side)
        elif attack == "SS":
            role = "F" if not has_cf and "F" not in roles else "A"
        else:
            role = ROLE.get(attack)
        if role is None or role in roles:
            return {}
        roles[role] = entry
    if roles.keys() != {"GK", "LB", "RB", "LCB", "RCB", "PL", "PR", "A", "F", "LW", "RW"}:
        return {}
    left, right = roles["PL"], roles["PR"]
    if left[1] == "DMF" and right[1] != "DMF":
        roles.update(P=right, Q=left, ML=roles["A"], MR=right)
    else:
        roles.update(P=left, Q=right, ML=left, MR=roles["A"])
    return roles


def map_preset(roles, formation, attack_base="4-2-1-3"):
    mapping = SLOT_MAP[formation]
    if attack_base == "4-2-3-1":
        mapping = SLOT_MAP_4231.get(formation, mapping)
    players = []
    for role, (slot, x, y) in zip(mapping.split(), PRESETS[formation], strict=True):
        name, attack, positions, style = roles[role]
        if slot not in positions:
            return None
        if attack_base == "4-2-1-3":
            attack = DEFAULT_WINGER.get(attack, attack)
        players.append((name, attack, slot, x, y, style))
    if len({player[0] for player in players}) != 11:
        return None
    return players


def recommend(roles, links_for, attack_base="4-2-1-3"):
    if not roles:
        return None
    best, score = None, None
    for formation in PRESETS:
        players = map_preset(roles, formation, attack_base)
        if players is None:
            continue
        links = links_for([(name, slot, {style}) for name, _, slot, _, _, style in players])
        candidate = len(links), sum(attack != slot for _, attack, slot, *_ in players)
        if score is None or candidate > score:
            score = candidate
            best = {"formation": formation, "links": links, "players": [
                {"name": name, "slot": slot, "x": x, "y": y} for name, _, slot, x, y, _ in players]}
    return best
