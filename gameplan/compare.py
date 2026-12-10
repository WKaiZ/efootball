from gameplan.constants import SUB_WING_SLOTS, is_standard
from gameplan.squads import SQUAD_NAMES

LOWEST_RANK = 99


class _CardType:
    def __init__(self, card_type):
        self.card_type = card_type or ""


def is_standard_occupant(occ):
    return is_standard(_CardType(occ["card_type"]))


def _card_flags(occ, label):
    return (occ["position"] == label, label in occ["proficient_positions"], label in occ["semiproficient_positions"])


def starter_rank(occ, label):
    main, prof, _semi = _card_flags(occ, label)
    std = is_standard_occupant(occ)
    if main:
        return 2 if std else 0
    if prof:
        return 3 if std else 1
    return 4


def sub_rank(occ, label):
    main, prof, semi = _card_flags(occ, label)
    std = 1 if is_standard_occupant(occ) else 0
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
        return LOWEST_RANK
    if main:
        return 0 + std
    if prof:
        return 2 + std
    if semi:
        return 4 + std
    return LOWEST_RANK


def squad_index(name):
    return SQUAD_NAMES.index(name)


def brief(occ):
    if occ is None:
        return "VACANT"
    return f"{occ['name']} ({occ['position']}, {occ['card_type'] or '?'}, {occ['rating']:.2f}, #{occ['jersey']})"


def vacancies(sq):
    slots = sq["starters"] + (sq["substitutes"] or [])
    return sum(1 for s in slots if s["occupant"] is None)


def wildcard_entitlement(sq):
    return 1 + vacancies(sq)


def compare_section(squad_name, section, before_slots, after_slots, rank_fn):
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
                out.append({"squad": squad_name, "section": section, "slot": label,
                            "before": b, "after": a, "reason": reason})
    return out


def worse_slots(before, after):
    results = []
    after_by_name = {sq["name"]: sq for sq in after["squads"]}
    for bsq in before["squads"]:
        asq = after_by_name.get(bsq["name"])
        if asq is None:
            continue
        name = bsq["name"]
        results += compare_section(name, "starters", bsq["starters"], asq["starters"], starter_rank)
        if bsq["substitutes"] is not None and asq["substitutes"] is not None:
            results += compare_section(name, "substitutes", bsq["substitutes"], asq["substitutes"], sub_rank)
        if bsq["wildcards"] is not None and asq["wildcards"] is not None:
            for i, b in enumerate(bsq["wildcards"][:wildcard_entitlement(asq)]):
                a = asq["wildcards"][i] if i < len(asq["wildcards"]) else None
                reason = None
                if a is None:
                    reason = "wildcard gone"
                elif a["rating"] < b["rating"]:
                    reason = f"wildcard rating {b['rating']:.2f} -> {a['rating']:.2f}"
                if reason:
                    results.append({"squad": name, "section": "wildcard", "slot": f"WILD{i + 1}",
                                    "before": b, "after": a, "reason": reason})
    return results


def format_worse(slots):
    return [
        f"{s['squad']} {s['section']} {s['slot']}: {brief(s['before'])} -> {brief(s['after'])} [{s['reason']}]"
        for s in slots
    ]
