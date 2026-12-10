from gameplan.candidates import all_roles_of, best_rated, report_candidates
from gameplan.constants import SUB_WING_SLOTS, is_standard

INITIAL_SUB_TIERS = (
    ("direct", False, "initial_sub_nonstandard_direct"),
    ("direct", True, "initial_sub_standard_direct"),
    ("SS", False, "initial_sub_nonstandard_ss"),
    ("SS", True, "initial_sub_standard_ss"),
)


def initial_sub_candidates(slot, roles_by_pos, used_ids, candidate_observer=None):
    for source, want_standard, stage in INITIAL_SUB_TIERS:
        if source == "SS" and slot not in SUB_WING_SLOTS:
            break
        pool = roles_by_pos.get(slot if source == "direct" else "SS", [])
        candidates = [r for r in pool if r.player_id not in used_ids and is_standard(r) == want_standard]
        report_candidates(candidate_observer, candidates, slot, stage)
        if candidates:
            return candidates
    return []


def starter_stage_selectors(roles_by_pos):
    all_roles = all_roles_of(roles_by_pos)

    def cand_stage_a(slot, used_ids):
        return [r for r in roles_by_pos.get(slot, []) if r.player_id not in used_ids and not is_standard(r)]

    def cand_stage_b(slot, used_ids):
        return [r for r in all_roles
                if r.player_id not in used_ids and slot in r.proficient_positions and not is_standard(r)]

    def cand_stage_c(slot, used_ids):
        return [r for r in roles_by_pos.get(slot, []) if r.player_id not in used_ids and is_standard(r)]

    def cand_stage_d(slot, used_ids):
        return [r for r in all_roles
                if r.player_id not in used_ids and slot in r.proficient_positions and is_standard(r)]

    return cand_stage_a, cand_stage_b, cand_stage_c, cand_stage_d


def fill_best_first(open_slots, candidates_for, place):
    unfilled = set(sorted(open_slots))
    while unfilled:
        best_player, best_idx, best_rating = None, None, -1e18
        for idx in unfilled:
            candidates = candidates_for(idx)
            if not candidates:
                continue
            top = best_rated(candidates)
            if top.rating > best_rating:
                best_player, best_idx, best_rating = top, idx, top.rating
        if best_player is None:
            break
        place(best_idx, best_player)
        unfilled.remove(best_idx)


def choose_starters(formation, roles_by_pos, candidate_observer=None):
    starters = [None] * len(formation)
    used_ids = set()

    for selector in starter_stage_selectors(roles_by_pos):
        stage = f"starter_{selector.__name__}"

        def candidates_for(idx, selector=selector, stage=stage):
            candidates = selector(formation[idx], used_ids)
            report_candidates(candidate_observer, candidates, formation[idx], stage)
            return candidates

        def place(idx, player):
            starters[idx] = player
            used_ids.add(player.player_id)

        fill_best_first([i for i, p in enumerate(starters) if p is None], candidates_for, place)
    return starters


def choose_initial_subs(formation, roles_by_pos, starters, candidate_observer=None):
    subs = [None] * len(formation)
    used_ids = {p.player_id for p in starters if p is not None}

    def candidates_for(idx):
        return initial_sub_candidates(formation[idx], roles_by_pos, used_ids, candidate_observer)

    def place(idx, player):
        subs[idx] = player
        used_ids.add(player.player_id)

    fill_best_first([i for i, p in enumerate(starters) if p is not None], candidates_for, place)
    return subs


def choose_initial_lineup(formation, roles_by_pos, candidate_observer=None):
    starters = choose_starters(formation, roles_by_pos, candidate_observer)
    subs = choose_initial_subs(formation, roles_by_pos, starters, candidate_observer)
    return starters, subs


def all_unique(players):
    seen = set()
    for p in players:
        if p is None:
            continue
        if p.player_id in seen:
            return False
        seen.add(p.player_id)
    return True
