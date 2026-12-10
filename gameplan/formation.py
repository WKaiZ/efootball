from gameplan.builder import build_gameplan

DEFAULT_FORMATION = ("CF", "LWF", "RWF", "AMF", "CMF", "DMF", "LB", "CB", "CB", "RB", "GK")
ALTERNATE_SLOTS = {
    "LWF": ("LMF",),
    "RWF": ("RMF",),
    "CF": ("SS",),
    "AMF": ("SS",),
}
SPECIAL_TIER = {"SHOWTIME": 1, "EPIC": 2, "BIGTIME": 2}


def special_tier(role):
    return SPECIAL_TIER.get(role.card_type.strip().upper(), 0)


def rendered_special_tier(plan, slot_index, position):
    tier = 0
    starters, subs = plan[0], plan[1]
    for lineup in (starters, subs):
        if slot_index >= len(lineup):
            continue
        assignment = lineup[slot_index]
        if assignment is not None and assignment.player.position == position:
            tier = max(tier, special_tier(assignment.player))
    return tier


def best_tier_by_position(roles_by_pos):
    best = {}
    for roles in roles_by_pos.values():
        for role in roles:
            best[role.position] = max(best.get(role.position, 0), special_tier(role))
    return best


def choose_formation(history, roles_by_pos, base_formation=DEFAULT_FORMATION):
    selected = list(base_formation)
    plan = build_gameplan(history, roles_by_pos, selected)
    best_tier = best_tier_by_position(roles_by_pos)
    for slot_index, position in enumerate(list(selected)):
        for alternate in ALTERNATE_SLOTS.get(position, ()):
            current_tier = rendered_special_tier(plan, slot_index, position)
            if best_tier.get(alternate, 0) <= current_tier:
                continue
            trial = selected[:]
            trial[slot_index] = alternate
            trial_plan = build_gameplan(history, roles_by_pos, trial)
            if rendered_special_tier(trial_plan, slot_index, alternate) > current_tier:
                selected = trial
                plan = trial_plan
    return selected, plan
