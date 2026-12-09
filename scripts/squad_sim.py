import os
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common.country_locator import resolve_country_dir
from gameplan.constants import SUB_WING_SLOTS, is_standard
from gameplan.data import load_roles
from gameplan.models import Assignment, PlayerRole
from scripts.draft_gameplan import BENCH_GROUPS, SQUAD_NAMES, draft_squads, squad_lines, render_lines
from scripts.fetch_game_data import parse_line, resolve_players_file


def _occupant(assignment):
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


def country_group(country):
    folder = resolve_country_dir(country)
    return os.path.basename(os.path.dirname(os.path.abspath(folder)))


def _country_name(country):
    return os.path.basename(os.path.normpath(country.strip()))


def simulate(conn, country, roles_by_pos=None, group=None):
    country_name = _country_name(country)
    if group is None:
        group = country_group(country)
    if roles_by_pos is None:
        roles_by_pos = load_roles(conn, country_name)
    raw = draft_squads(conn, roles_by_pos, group)
    compact = group == "backup" and len(raw) == 1
    reserve = group == "reserve" and len(raw) == 1
    squads = []
    for i, (slots, st, sb, wc) in enumerate(raw):
        starters = [{"slot": s, "occupant": _occupant(a)} for s, a in zip(slots, st)]
        if reserve:
            subs, wildcards = None, None
        elif compact:
            subs = [{"slot": label, "occupant": _occupant(a)} for (label, _g), a in zip(BENCH_GROUPS, sb)]
            wildcards = [_occupant(a) for a in wc]
        else:
            subs = [{"slot": s, "occupant": _occupant(a)} for s, a in zip(slots, sb)]
            wildcards = [_occupant(a) for a in wc]
        squads.append({
            "name": SQUAD_NAMES[i],
            "formation": list(slots),
            "starters": starters,
            "substitutes": subs,
            "wildcards": wildcards,
            "compact_bench": compact,
        })
    return {"country": country_name, "group": group, "squads": squads}


def _assignment(slot, occ):
    if occ is None:
        return None
    role = PlayerRole(
        player_id=occ["player_id"], name=occ["name"], position=occ["position"],
        rating=occ["rating"], recent=occ["recent"], card_type=occ["card_type"],
        proficient_positions=set(occ["proficient_positions"]),
        semiproficient_positions=set(occ["semiproficient_positions"]),
    )
    return Assignment(slot=slot, player=role, jersey=occ["jersey"])


def render(sim):
    raw = []
    for sq in sim["squads"]:
        st = [_assignment(s["slot"], s["occupant"]) for s in sq["starters"]]
        sb = [_assignment(s["slot"], s["occupant"]) for s in (sq["substitutes"] or [])]
        if not sq["compact_bench"] and sq["substitutes"] is None:
            sb = [None] * len(st)
        wc = [_assignment("WILD", o) for o in (sq["wildcards"] or [])]
        raw.append((sq["formation"], st, sb, wc))
    return "\n".join(render_lines(squad_lines(raw, sim["group"]))) + "\n"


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
_BENCH_LABELS = [label for label, _group in BENCH_GROUPS]


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def load_players_rows(country):
    rows = []
    with open(resolve_players_file(country), encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            ok, data = parse_line(stripped, n)
            if not ok:
                raise ValueError(data["error"])
            rows.append(data)
    return rows


def _split_positions(value):
    if isinstance(value, str):
        return sorted({p.strip().upper() for p in value.split(",") if p.strip()})
    return sorted({p.strip().upper() for p in (value or ())})


def _match_player_row(name, pos, rating, players_rows):
    same_pos = [r for r in players_rows if r["position"].upper() == pos]
    tests = (
        lambda r: r["name"] == name and round(float(r["rating"]), 2) == rating,
        lambda r: _norm(r["name"]) == _norm(name) and round(float(r["rating"]), 2) == rating,
        lambda r: _norm(r["name"]) == _norm(name),
        lambda r: round(float(r["rating"]), 2) == rating,
    )
    for test in tests:
        hits = [r for r in same_pos if test(r)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            if len({(r["card_type"], tuple(_split_positions(r["proficient_positions"])),
                     tuple(_split_positions(r["semiproficient_positions"]))) for r in hits}) == 1:
                return hits[0]
    return None


def parse_squad_file(text, players_rows, country=None, group=None, strict=True):
    squads = []
    current = None
    section = None

    def new_squad(name):
        sq = {"name": name, "formation": [], "starters": [], "substitutes": [],
              "wildcards": [], "compact_bench": False, "_seen": set()}
        squads.append(sq)
        return sq

    for line in text.splitlines():
        low = line.strip().lower()
        m = _SQUAD_HEADER_RE.match(line)
        if m:
            current = new_squad(m.group(1).capitalize())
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
        vm = _VACANT_RE.match(line)
        if vm:
            slot, occ = vm["slot"], None
        else:
            rm = None
            for rx in _ROW_RES:
                rm = rx.match(line)
                if rm:
                    break
            if not rm or rm["slot"] == "SLOT":
                continue
            slot = rm["slot"]
            name, pos = rm["name"].strip(), rm["pos"]
            rating = round(float(rm["rating"]), 2)
            row = _match_player_row(name, pos, rating, players_rows)
            if row is None and strict:
                raise ValueError(f"squad row not in players file: {name}, {pos}, {rating:.2f}")
            occ = {
                "player_id": None,
                "name": name,
                "position": pos,
                "rating": rating,
                "card_type": (row or {}).get("card_type", ""),
                "recent": bool((row or {}).get("recent", False)),
                "proficient_positions": _split_positions((row or {}).get("proficient_positions")),
                "semiproficient_positions": _split_positions((row or {}).get("semiproficient_positions")),
                "jersey": int(rm["num"]),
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
        if sq["substitutes"] is not None:
            sq["compact_bench"] = (
                [s["slot"] for s in sq["substitutes"]] == _BENCH_LABELS
            )

    if group is None:
        if len(squads) > 2:
            group = "contenders"
        elif len(squads) == 2:
            group = "challengers"
        elif squads and squads[0]["compact_bench"]:
            group = "backup"
        elif squads and squads[0]["substitutes"] is None:
            group = "reserve"
        else:
            group = "challengers"
    return {"country": country, "group": group, "squads": squads}


_LOWEST = 99


def _card_flags(occ, label):
    main = occ["position"] == label
    prof = label in occ["proficient_positions"]
    semi = label in occ["semiproficient_positions"]
    return main, prof, semi


def _standard(occ):
    return is_standard(type("C", (), {"card_type": occ["card_type"] or ""})())


def starter_rank(occ, label):
    main, prof, _semi = _card_flags(occ, label)
    std = _standard(occ)
    if main:
        return 2 if std else 0
    if prof:
        return 3 if std else 1
    return 4


def sub_rank(occ, label):
    main, prof, semi = _card_flags(occ, label)
    std = 1 if _standard(occ) else 0
    if label in SUB_WING_SLOTS:
        if main:
            return 0 + std
        if occ["position"] == "SS":
            return 2 + std
        if prof:
            return 4 + std
        if semi:
            return 6 + std
        if "SS" in occ["proficient_positions"]:
            return 8 + std
        if "SS" in occ["semiproficient_positions"]:
            return 10 + std
        return _LOWEST
    if main:
        return 0 + std
    if prof:
        return 2 + std
    if semi:
        return 4 + std
    return _LOWEST


def bench_rank(occ, label):
    group = dict(BENCH_GROUPS)[label]
    if occ["position"] in group:
        return 0
    if any(p in group for p in occ["proficient_positions"]):
        return 1
    if any(p in group for p in occ["semiproficient_positions"]):
        return 2
    return _LOWEST


def _brief(occ):
    if occ is None:
        return "VACANT"
    return f"{occ['name']} ({occ['position']}, {occ['card_type'] or '?'}, {occ['rating']:.2f}, #{occ['jersey']})"


def _vacancies(sq):
    slots = sq["starters"] + (sq["substitutes"] or [])
    return sum(1 for s in slots if s["occupant"] is None)


def _compare_section(squad_name, section, before_slots, after_slots, rank_fn):
    out = []
    n = max(len(before_slots), len(after_slots))
    groups = {}
    for i in range(n):
        after_label = after_slots[i]["slot"] if i < len(after_slots) else before_slots[i]["slot"]
        groups.setdefault(after_label, []).append(i)

    def key(occ, label):
        if occ is None:
            return (1, 0, 0)
        return (0, rank_fn(occ, label), -occ["rating"])

    for label, idxs in groups.items():
        befores = [before_slots[i]["occupant"] if i < len(before_slots) else None for i in idxs]
        afters = [after_slots[i]["occupant"] if i < len(after_slots) else None for i in idxs]
        if len(idxs) > 1:
            befores.sort(key=lambda o: key(o, label))
            afters.sort(key=lambda o: key(o, label))
        for b, a in zip(befores, afters):
            if b is None:
                continue
            reason = None
            if a is None:
                reason = "filled -> VACANT"
            else:
                rb, ra = rank_fn(b, label), rank_fn(a, label)
                if ra > rb:
                    reason = f"rank drop {rb} -> {ra}"
                elif ra == rb and a["rating"] < b["rating"]:
                    reason = f"same rank {rb}, rating {b['rating']:.2f} -> {a['rating']:.2f}"
            if reason:
                out.append({
                    "squad": squad_name, "section": section, "slot": label,
                    "before": b, "after": a, "reason": reason,
                })
    return out


def worse_slots(before, after):
    results = []
    after_by_name = {sq["name"]: sq for sq in after["squads"]}
    for bsq in before["squads"]:
        asq = after_by_name.get(bsq["name"])
        if asq is None:
            continue
        name = bsq["name"]
        results += _compare_section(name, "starters", bsq["starters"], asq["starters"], starter_rank)
        if bsq["substitutes"] is not None and asq["substitutes"] is not None:
            rank_fn = bench_rank if asq["compact_bench"] else sub_rank
            results += _compare_section(name, "substitutes", bsq["substitutes"], asq["substitutes"], rank_fn)
        if bsq["wildcards"] is not None and asq["wildcards"] is not None:
            entitled = 1 + _vacancies(asq)
            for i, b in enumerate(bsq["wildcards"][:entitled]):
                a = asq["wildcards"][i] if i < len(asq["wildcards"]) else None
                reason = None
                if a is None:
                    reason = "wildcard gone"
                elif a["rating"] < b["rating"]:
                    reason = f"wildcard rating {b['rating']:.2f} -> {a['rating']:.2f}"
                if reason:
                    results.append({
                        "squad": name, "section": "wildcard", "slot": f"WILD{i + 1}",
                        "before": b, "after": a, "reason": reason,
                    })
    return results


def format_worse(slots):
    return [
        f"{s['squad']} {s['section']} {s['slot']}: {_brief(s['before'])} -> {_brief(s['after'])} [{s['reason']}]"
        for s in slots
    ]


def check_country(conn, country):
    name = _country_name(country)
    folder = resolve_country_dir(country)
    with open(os.path.join(folder, f"{name}.txt"), encoding="utf-8") as fh:
        text = fh.read()
    sim = simulate(conn, country)
    before = parse_squad_file(text, load_players_rows(country), country=name, group=sim["group"])
    return worse_slots(before, sim), before, sim


if __name__ == "__main__":
    import sqlite3
    from contextlib import closing
    from gameplan.constants import DB_PATH

    db = os.environ.get("SQUAD_SIM_DB", DB_PATH)
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as connection:
        for arg in sys.argv[1:]:
            found, _b, _s = check_country(connection, arg)
            print(f"{arg}: {len(found)} slot(s) got worse")
            for line in format_worse(found):
                print(f"  {line}")
