import re
import unicodedata

from gameplan.models import Assignment, PlayerRole
from gameplan.render import render_squads
from gameplan.squads import SQUAD_NAMES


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
    reserve = group == "reserve" and len(squads) == 1
    out = []
    for i, (slots, st, sb, wc) in enumerate(squads):
        starters = [{"slot": s, "occupant": occupant(a)} for s, a in zip(slots, st)]
        if reserve:
            subs, wildcards = None, None
        else:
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


def assignment_from_occupant(slot, occ):
    if occ is None:
        return None
    role = PlayerRole(
        player_id=occ["player_id"], name=occ["name"], position=occ["position"],
        rating=occ["rating"], recent=occ["recent"], card_type=occ["card_type"],
        proficient_positions=set(occ["proficient_positions"]),
        semiproficient_positions=set(occ["semiproficient_positions"]),
    )
    return Assignment(slot=slot, player=role, jersey=occ["jersey"])


def render_snapshot(sim):
    squads = []
    for sq in sim["squads"]:
        st = [assignment_from_occupant(s["slot"], s["occupant"]) for s in sq["starters"]]
        if sq["substitutes"] is None:
            sb = [None] * len(st)
        else:
            sb = [assignment_from_occupant(s["slot"], s["occupant"]) for s in sq["substitutes"]]
        wc = [assignment_from_occupant("WILD", o) for o in (sq["wildcards"] or [])]
        squads.append((sq["formation"], st, sb, wc))
    return render_squads(squads, sim["group"])


_ROW_RES = (
    re.compile(
        r"^\s*\[(?P<slot>[A-Z]+)\]\s+(?P<name>.+?)\s+\((?P<pos>[A-Z]+)\)\s+"
        r"rating\s+(?P<rating>[\d.]+)\s+#(?P<num>\d+)\s*$"),
    re.compile(
        r"^\s*(?P<slot>[A-Z]{2,4})\s+(?P<name>\S.*?)\s+(?P<pos>[A-Z]{2,3})\s+"
        r"(?P<rating>\d+(?:\.\d+)?)\s+#(?P<num>\d+)\s*$"),
)
_VACANT_RE = re.compile(r"^\s*\[?(?P<slot>[A-Z]{2,4})\]?\s+VACANT\s*$")
_SQUAD_HEADER_RE = re.compile(r"^\s*(first|second|third)\s+squad\s*$", re.I)


def fold_name(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def split_positions(value):
    if isinstance(value, str):
        return sorted({p.strip().upper() for p in value.split(",") if p.strip()})
    return sorted({p.strip().upper() for p in (value or ())})


def match_player_row(name, pos, rating, players_rows):
    same_pos = [r for r in players_rows if r["position"].upper() == pos]
    tests = (
        lambda r: r["name"] == name and round(float(r["rating"]), 2) == rating,
        lambda r: fold_name(r["name"]) == fold_name(name) and round(float(r["rating"]), 2) == rating,
        lambda r: fold_name(r["name"]) == fold_name(name),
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


def _parse_row(line):
    for rx in _ROW_RES:
        match = rx.match(line)
        if match:
            return match
    return None


def parse_squad_text(text, players_rows, country=None, group=None, strict=True):
    squads = []
    current = None
    section = None

    def new_squad(name):
        sq = {"name": name, "formation": [], "starters": [], "substitutes": [], "wildcards": [], "_seen": set()}
        squads.append(sq)
        return sq

    for line in text.splitlines():
        low = line.strip().lower()
        header = _SQUAD_HEADER_RE.match(line)
        if header:
            current = new_squad(header.group(1).capitalize())
            section = None
            continue
        if low.startswith(("starters", "substitutes", "wildcard")):
            if current is None:
                current = new_squad("First")
            section = low.split(":")[0].rstrip()
            section = {"starters": "starters", "substitutes": "substitutes"}.get(section, "wildcards")
            current["_seen"].add(section)
            continue
        if section is None:
            continue
        vacant = _VACANT_RE.match(line)
        if vacant:
            slot, occ = vacant["slot"], None
        else:
            row_match = _parse_row(line)
            if not row_match or row_match["slot"] == "SLOT":
                continue
            slot = row_match["slot"]
            name, pos = row_match["name"].strip(), row_match["pos"]
            rating = round(float(row_match["rating"]), 2)
            row = match_player_row(name, pos, rating, players_rows)
            if row is None and strict:
                raise ValueError(f"squad row not in players file: {name}, {pos}, {rating:.2f}")
            row = row or {}
            occ = {
                "player_id": None,
                "name": name,
                "position": pos,
                "rating": rating,
                "card_type": row.get("card_type", ""),
                "recent": bool(row.get("recent", False)),
                "proficient_positions": split_positions(row.get("proficient_positions")),
                "semiproficient_positions": split_positions(row.get("semiproficient_positions")),
                "jersey": int(row_match["num"]),
            }
        if section == "wildcards":
            if occ is not None:
                current["wildcards"].append(occ)
            continue
        current[section].append({"slot": slot, "occupant": occ})

    for sq in squads:
        seen = sq.pop("_seen")
        sq["formation"] = [s["slot"] for s in sq["starters"]]
        if "substitutes" not in seen:
            sq["substitutes"] = None
        if "wildcards" not in seen:
            sq["wildcards"] = None

    if group is None:
        if len(squads) > 2:
            group = "contenders"
        elif len(squads) == 2:
            group = "challengers"
        elif squads and squads[0]["substitutes"] is None:
            group = "reserve"
        else:
            group = "backup"
    return {"country": country, "group": group, "squads": squads}
