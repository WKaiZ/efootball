from gameplan.data import split_positions
from gameplan.squads import SQUAD_NAMES, SQUADS_PER_GROUP
from jersey_fetch.names import normalize_name


def occupant(assignment):
    if assignment is None:
        return None
    p = assignment.player
    return {
        "player_id": p.player_id,
        "name": p.name,
        "position": p.position,
        "rating": float(p.rating),
        "card_type": p.card_type,
        "recent": bool(p.recent),
        "proficient_positions": sorted(p.proficient_positions or ()),
        "semiproficient_positions": sorted(p.semiproficient_positions or ()),
        "jersey": assignment.jersey,
    }


def snapshot_from_squads(country, group, squads):
    out = []
    for i, (slots, st, sb, wc) in enumerate(squads):
        starters = [{"slot": s, "occupant": occupant(a)} for s, a in zip(slots, st)]
        subs = [{"slot": s, "occupant": occupant(a)} for s, a in zip(slots, sb)]
        wildcards = [occupant(a) for a in wc]
        out.append({
            "name": SQUAD_NAMES[i],
            "formation": list(slots),
            "starters": starters,
            "substitutes": subs,
            "wildcards": wildcards,
        })
    return {"country": country, "group": group, "squads": out}


def match_player_row(name, pos, rating, players_rows):
    same_pos = [r for r in players_rows if r["position"].upper() == pos]
    tests = (
        lambda r: r["name"] == name and round(float(r["rating"]), 2) == rating,
        lambda r: normalize_name(r["name"]) == normalize_name(name) and round(float(r["rating"]), 2) == rating,
        lambda r: normalize_name(r["name"]) == normalize_name(name),
        lambda r: round(float(r["rating"]), 2) == rating,
    )
    for test in tests:
        hits = [r for r in same_pos if test(r)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            if len({(r["card_type"], tuple(split_positions(r["proficient_positions"])),
                     tuple(split_positions(r["semiproficient_positions"]))) for r in hits}) == 1:
                return hits[0]
    return None


def _occupant_of_row(squad_row, players_rows, strict):
    if squad_row["player"] is None:
        return None
    name, pos, rating = squad_row["player"], squad_row["position"], round(float(squad_row["rating"]), 2)
    row = match_player_row(name, pos, rating, players_rows)
    if row is None and strict:
        raise ValueError(f"squad row not in players file: {name}, {pos}, {rating:.2f}")
    row = row or {}
    return {
        "player_id": None,
        "name": name,
        "position": pos,
        "rating": rating,
        "card_type": row.get("card_type", ""),
        "recent": bool(row.get("recent", False)),
        "proficient_positions": split_positions(row.get("proficient_positions")),
        "semiproficient_positions": split_positions(row.get("semiproficient_positions")),
        "jersey": squad_row["number"],
    }


def snapshot_from_rows(squad_rows, players_rows, country=None, group=None, strict=True):
    squads = {}
    for row in squad_rows:
        squad = squads.setdefault(row["squad"], {"name": row["squad"].capitalize(), "formation": [], "starters": [],
                                                 "substitutes": [], "wildcards": []})
        occ = _occupant_of_row(row, players_rows, strict)
        if row["section"] == "wildcard":
            if occ is not None:
                squad["wildcards"].append(occ)
            continue
        squad[row["section"]].append({"slot": row["slot"], "occupant": occ})
    squads = list(squads.values())
    for squad in squads:
        squad["formation"] = [s["slot"] for s in squad["starters"]]
    if group is None:
        group = next((g for g, count in SQUADS_PER_GROUP.items() if count == len(squads)), "reserve")
    return {"country": country, "group": group, "squads": squads}
