import json

from gameplan import compare
from gameplan.squads import SQUAD_NAMES


SLIM_KEYS = ("name", "position", "rating", "card_type", "recent", "proficient_positions",
             "semiproficient_positions", "jersey")


def _slim(occ):
    return None if occ is None else {k: occ[k] for k in SLIM_KEYS if k in occ}


def target_key(t):
    b = t["before"] or {}
    kind = "upgrade" if t.get("upgrade") else "worse"
    return f"{kind}|{t['squad']}|{t['section']}|{t['slot']}|{b.get('name')}|{b.get('position')}|{b.get('rating')}"


def make_target(w, ref_sim, origin):
    t = {k: w[k] for k in ("squad", "section", "slot", "reason")}
    t.update(before=_slim(w["before"]), after=_slim(w["after"]), origin=origin)
    if w["section"] != "wildcard":
        sq = next(s for s in ref_sim["squads"] if s["name"] == w["squad"])
        t["ref"] = [{"slot": s["slot"], "occupant": _slim(s["occupant"])} for s in sq[w["section"]]]
    return t


def _squad(sim, name):
    return next((s for s in sim["squads"] if s["name"] == name), None)


def special_wildcard(t, sim):
    if t["section"] != "wildcard":
        return None
    cur = (_squad(sim, t["squad"]) or {}).get("wildcards") or []
    i = int(t["slot"][4:]) - 1
    occ = cur[i] if i < len(cur) else None
    return occ if occ is not None and not compare.is_standard_occupant(occ) else None


def _wildcard(t, sq):
    i = int(t["slot"][4:]) - 1
    return i, sq["wildcards"] or [], i < 1 + compare.vacancies(sq)


def still_worse(t, sim):
    sq = _squad(sim, t["squad"])
    if sq is None:
        return False
    if t["section"] == "wildcard":
        i, cur, exists = _wildcard(t, sq)
        if not exists:
            return False
        return i >= len(cur) or cur[i]["rating"] < t["before"]["rating"]
    if t["section"] == "starters":
        cur, rank = sq["starters"], compare.starter_rank
    else:
        cur = sq["substitutes"] or []
        rank = compare.sub_rank
    b = t["before"]
    found = compare.compare_section(t["squad"], t["section"], t["ref"], cur, rank)
    return any(f["slot"] == t["slot"] and f["before"]["name"] == b["name"]
               and f["before"]["position"] == b["position"] for f in found)


def _same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return a["name"] == b["name"] and a["position"] == b["position"] and a["rating"] == b["rating"]


def still_open(t, sim):
    if not t.get("upgrade"):
        return still_worse(t, sim)
    sq = _squad(sim, t["squad"])
    if sq is None:
        return False
    b = t["before"]
    if t["section"] == "wildcard":
        i, cur, exists = _wildcard(t, sq)
        if not exists:
            return False
        return _same(cur[i] if i < len(cur) else None, b)
    slots = [s for s in sq[t["section"]] or [] if s["slot"] == t["slot"]]
    if any(_same(s["occupant"], b) for s in slots):
        return True
    return any(_reopen_upgrade(t, s["occupant"]) for s in slots)


def _reopen_upgrade(t, occ):
    if occ is None or compare.is_standard_occupant(occ):
        return False
    reason = upgrade_reason(t["section"], t["slot"], occ)
    if reason is None:
        return False
    slim = _slim(occ)
    t.update(before=slim, after=slim, reason=f"upgrade: {reason}")
    return True


def upgrade_reason(section, label, occ):
    if occ is None:
        return "VACANT"
    if compare.is_standard_occupant(occ):
        return f"Standard occupant {occ['rating']:.2f}"
    if section != "substitutes":
        return None
    rank = compare.sub_rank(occ, label)
    if rank == 0:
        return None
    if label in compare.SUB_WING_SLOTS and occ["position"] == "SS":
        return "SS on a wing"
    return f"non-Standard sub rank {rank}"


def upgrade_targets(sim, taken=()):
    taken = {(t["squad"], t["section"], t["slot"], json.dumps(t["after"], sort_keys=True)) for t in taken}
    out = []
    for sq in sim["squads"]:
        for section in ("starters", "substitutes"):
            for s in sq[section] or []:
                occ = s["occupant"]
                reason = upgrade_reason(section, s["slot"], occ)
                if reason is None:
                    continue
                w = {"squad": sq["name"], "section": section, "slot": s["slot"], "reason": f"upgrade: {reason}",
                     "before": occ, "after": occ}
                out.append(w)
        if sq["wildcards"] is not None:
            cur = sq["wildcards"]
            for i in range(1 + compare.vacancies(sq)):
                occ = cur[i] if i < len(cur) else None
                if occ is not None and not compare.is_standard_occupant(occ):
                    continue
                reason = "VACANT" if occ is None else f"wildcard by rating {occ['rating']:.2f}"
                out.append({"squad": sq["name"], "section": "wildcard", "slot": f"WILD{i + 1}",
                            "reason": f"upgrade: {reason}", "before": occ, "after": occ})
    targets = []
    for w in out:
        t = make_target(w, sim, "upgrade")
        t["upgrade"] = True
        if (t["squad"], t["section"], t["slot"], json.dumps(t["after"], sort_keys=True)) in taken:
            continue
        targets.append(t)
    return targets


def _is_card(occ, pid, pos, card_type):
    if not occ or str(occ["player_id"]) != str(pid):
        return False
    return pos is None or (occ["position"] == pos and occ["card_type"] == card_type)


def placements(sim, pid, pos=None, card_type="Standard"):
    out = []
    for i, sq in enumerate(sim["squads"]):
        for sec in ("starters", "substitutes"):
            for s in sq[sec] or []:
                if _is_card(s["occupant"], pid, pos, card_type):
                    out.append((i, sec, s["slot"]))
        for o in sq["wildcards"] or []:
            if _is_card(o, pid, pos, card_type):
                out.append((i, "wildcard", "WILD"))
    return out


def target_positions(t):
    if t["section"] == "wildcard":
        return [None]
    return [t["slot"]]


def verdict(t, places):
    ti = SQUAD_NAMES.index(t["squad"])
    mine = [p for p in places if p[0] <= ti]
    if t["section"] == "wildcard":
        if any(p[0] == ti and p[1] == "wildcard" for p in mine):
            return "made"
        return "elsewhere" if mine else "out"
    labels = {t["slot"]}
    if any(p[0] == ti and p[1] != "wildcard" and p[2] in labels for p in mine):
        return "made"
    if all(p[0] == ti and p[1] == "wildcard" for p in mine):
        return "out"
    return "elsewhere"


def filled(t, places):
    if t["section"] == "wildcard":
        return verdict(t, places) == "made"
    ti = SQUAD_NAMES.index(t["squad"])
    labels = {t["slot"]}
    return any(p[0] == ti and p[1] == t["section"] and p[2] in labels for p in places)


def landed(t, places, sim):
    return verdict(t, places) == "made" and (filled(t, places) or not still_open(t, sim))


def describe_places(sim, places):
    if not places:
        return "not selected"
    return ", ".join(f"{sim['squads'][i]['name']} {sec} {slot}" for i, sec, slot in places)


def short_occupant(occ):
    if occ is None:
        return "VACANT"
    return f"{occ['name']} ({occ['position']} {occ['rating']:.2f})"


def short_target(t):
    if t.get("upgrade"):
        return f"{t['squad']} {t['section']} {t['slot']}: {short_occupant(t['before'])} (upgrade)"
    origin = "" if t["origin"] == "baseline" else f" ({t['origin']})"
    before, after = short_occupant(t["before"]), short_occupant(t["after"])
    return f"{t['squad']} {t['section']} {t['slot']}: {before} -> {after}{origin}"


def _club_note(nums):
    return f" ({nums['club']})" if nums.get("club") else ""


def numbers_text(nums):
    return "/".join(str(n) for n in nums["numbers"]) + _club_note(nums)


def no_numbers_text(nums):
    return f"{nums['status'].replace('_', ' ')}: {nums['note']}{_club_note(nums)}"


def describe_target(t):
    head = f"{t['squad']} {t['section']} {t['slot']}"
    brief = compare.brief
    if t.get("upgrade"):
        return f"{head}: {brief(t['before'])} [{t['reason']}] ({t['origin']})"
    return f"{head}: {brief(t['before'])} -> {brief(t['after'])} [{t['reason']}] ({t['origin']})"
