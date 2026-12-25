from gameplan.squads import SQUAD_NAMES


def order_cb_pairs_by_rating(pairs):
    cb_indices = [i for i, (slot, _assignment) in enumerate(pairs) if slot == "CB"]
    ordered = sorted(
        (pairs[i][1] for i in cb_indices),
        key=lambda assignment: assignment.player.rating if assignment is not None else float("-inf"),
        reverse=True,
    )
    for i, assignment in zip(cb_indices, ordered):
        pairs[i] = (pairs[i][0], assignment)
    return pairs


def _row(squad, section, slot, assignment):
    row = {"squad": squad, "section": section, "slot": slot, "player": None, "position": None, "rating": None,
           "number": None}
    if assignment is None:
        return row
    p = assignment.player
    return {**row, "slot": assignment.slot, "player": p.name, "position": p.position, "rating": p.rating,
            "number": assignment.jersey}


def squad_rows(squads):
    rows = []
    for name, (slots, starters, substitutes, wildcards) in zip(SQUAD_NAMES, squads):
        squad = name.lower()
        for section, assignments in (("starters", starters), ("substitutes", substitutes)):
            pairs = order_cb_pairs_by_rating(list(zip(slots, assignments)))
            rows += [_row(squad, section, slot, assignment) for slot, assignment in pairs]
        rows += [_row(squad, "wildcard", a.slot, a) for a in wildcards] or [_row(squad, "wildcard", "WILD", None)]
    return rows
