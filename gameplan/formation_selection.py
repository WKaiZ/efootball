from gameplan.builder import build_gameplan
from gameplan.formation import DEFAULT_FORMATION, FORMATION


_ALTERNATES = {
    "LWF": ("LMF",),
    "RWF": ("RMF",),
    "CF": ("SS",),
    "AMF": ("SS",),
}
_SPECIAL_TIER = {"SHOWTIME": 1, "EPIC": 2, "BIGTIME": 2}


def _rendered_special_tier(assignments, slot_index, position):
    tier = 0
    for lineup in assignments[:2]:
        if slot_index >= len(lineup):
            continue
        assignment = lineup[slot_index]
        if assignment is not None and assignment.player.position == position:
            tier = max(
                tier,
                _card_tier(assignment.player),
            )
    return tier


def _card_tier(role):
    return _SPECIAL_TIER.get(role.card_type.strip().upper(), 0)


def choose_formation(conn, roles_by_pos, base_formation=None):
    return choose_formation_plan(conn, roles_by_pos, base_formation)[0]


def choose_formation_plan(conn, roles_by_pos, base_formation=None):
    """The chosen slots and the gameplan already built for them (what build_gameplan returns with
    FORMATION set to those slots)."""
    selected = list(base_formation or DEFAULT_FORMATION)
    FORMATION[:] = selected
    rendered = build_gameplan(conn, roles_by_pos)
    best_tier = {}
    for roles in roles_by_pos.values():
        for r in roles:
            best_tier[r.position] = max(best_tier.get(r.position, 0), _card_tier(r))
    for slot_index, position in enumerate(selected):
        for alternate in _ALTERNATES.get(position, ()):
            current_tier = _rendered_special_tier(rendered, slot_index, position)
            # The trial only wins with an alternate-position card above current_tier in that slot; when no
            # such card exists, building it cannot change the choice.
            if best_tier.get(alternate, 0) <= current_tier:
                continue

            trial = selected[:]
            trial[slot_index] = alternate
            FORMATION[:] = trial
            candidate = build_gameplan(conn, roles_by_pos)
            candidate_tier = _rendered_special_tier(candidate, slot_index, alternate)
            if candidate_tier > current_tier:
                selected = trial
                rendered = candidate

    FORMATION[:] = selected
    return selected, rendered
