import math

from gameplan.constants import SUB_WING_SLOTS, is_standard


def report_candidates(observer, candidates, slot, stage):
    if observer is None or not candidates:
        return
    top = max(math.floor(c.rating) for c in candidates)
    for candidate in candidates:
        if math.floor(candidate.rating) >= top:
            observer(candidate, slot, stage)


def best_rated(candidates):
    return max(candidates, key=lambda r: r.rating)


def all_roles_of(roles_by_pos):
    return [role for roles in roles_by_pos.values() for role in roles]


def find_player_index(players, player_id):
    for i, p in enumerate(players):
        if p is not None and p.player_id == player_id:
            return i
    return None


def usable_or_on_bench(role, used_ids, subs):
    if role.player_id not in used_ids:
        return True
    return bool(subs) and any(sp and sp.player_id == role.player_id for sp in subs)


def player_max_rating(all_roles, player_id):
    ratings = [r.rating for r in all_roles if r.player_id == player_id]
    return max(ratings) if ratings else 0.0


def preferred_card_for_slot(all_roles, player_id, slot, fallback=None):
    main_cards = [r for r in all_roles if r.player_id == player_id and r.position == slot]
    if main_cards:
        return best_rated(main_cards)
    return fallback


def next_candidate_for_slot(slot, roles_by_pos, used_ids, excluded_ids, subs=None, candidate_observer=None):
    candidates = [
        r for r in roles_by_pos.get(slot, [])
        if r.player_id not in excluded_ids and usable_or_on_bench(r, used_ids, subs)
    ]
    if not candidates:
        return None
    selected = best_rated(candidates)
    report_candidates(candidate_observer, [selected], slot, "jersey_replacement")
    return selected


SUB_WING_TIERS = (
    ("direct", False, "wing_sub_nonstandard_direct"),
    ("direct", True, "wing_sub_standard_direct"),
    ("SS", False, "wing_sub_nonstandard_ss"),
    ("SS", True, "wing_sub_standard_ss"),
)


def next_candidate_for_sub_wing(slot, roles_by_pos, used_ids, excluded_ids, subs=None, candidate_observer=None):
    for source, want_standard, stage in SUB_WING_TIERS:
        pool = roles_by_pos.get(slot if source == "direct" else "SS", [])
        candidates = [
            r for r in pool
            if r.player_id not in excluded_ids
            and usable_or_on_bench(r, used_ids, subs)
            and is_standard(r) == want_standard
        ]
        report_candidates(candidate_observer, candidates, slot, stage)
        if candidates:
            return best_rated(candidates)
    return None


def next_candidate_for_sub(slot, roles_by_pos, used_ids, excluded_ids, subs=None, candidate_observer=None):
    if slot in SUB_WING_SLOTS:
        return next_candidate_for_sub_wing(slot, roles_by_pos, used_ids, excluded_ids, subs, candidate_observer)
    return next_candidate_for_slot(slot, roles_by_pos, used_ids, excluded_ids, subs, candidate_observer)


def try_free_jersey_via_swap(history, candidate, used_numbers, assignments, lineup_players, protected_ids=None):
    if not candidate.recent:
        return None, None
    _, prefs = history.preferences(candidate)
    holder_of = {number: pid for pid, number in assignments.items()}
    by_id = {p.player_id: p for p in lineup_players if p is not None}
    protected = set(protected_ids) if protected_ids else set()
    for number in prefs:
        if number not in used_numbers:
            return number, None
        holder_id = holder_of.get(number)
        if holder_id is None or holder_id in protected:
            continue
        holder = by_id.get(holder_id)
        if holder is None or holder.recent:
            continue
        _, holder_prefs = history.preferences(holder)
        for alternate in holder_prefs:
            if alternate == number or alternate in used_numbers:
                continue
            return number, (holder_id, alternate)
    return None, None


def refill_empty_subs(formation, subs, used_ids, sub_excluded, roles_by_pos, candidate_observer=None):
    for j, sp in enumerate(subs):
        if sp is not None:
            continue
        excluded = sub_excluded.setdefault(j, set())
        replacement = next_candidate_for_sub(
            formation[j], roles_by_pos, used_ids, excluded, candidate_observer=candidate_observer
        )
        subs[j] = replacement
        if replacement is not None:
            used_ids.add(replacement.player_id)
