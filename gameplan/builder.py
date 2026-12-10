from gameplan.candidates import (
    all_roles_of,
    best_rated,
    find_player_index,
    next_candidate_for_sub,
    player_max_rating,
    preferred_card_for_slot,
    refill_empty_subs,
    report_candidates,
    try_free_jersey_via_swap,
    usable_or_on_bench,
)
from gameplan.constants import MATCH_STAGES, SUB_WING_SLOTS, is_standard, plays_slot
from gameplan.jerseys import (
    assign_jerseys,
    choose_jersey_for_player,
    recent_reserved_numbers,
)
from gameplan.lineup import all_unique, choose_initial_lineup
from gameplan.models import Assignment

STARTER_STAGES = (
    ("main", False),
    ("proficient", False),
    ("main", True),
    ("proficient", True),
)
SUB_VACANCY_STAGES = MATCH_STAGES[1:]
WING_SS_VACANCY_STAGES = (
    ("ss_proficient", False),
    ("ss_proficient", True),
    ("ss_semiproficient", False),
    ("ss_semiproficient", True),
)


def build_gameplan(history, roles_by_pos, formation, candidate_observer=None):
    return GameplanBuilder(history, roles_by_pos, formation, candidate_observer).build()


def vacancy_stage_matches(slot, role, stage):
    if stage in ("main", "proficient", "semiproficient"):
        return plays_slot(role, slot, stage)
    if stage == "ss_proficient":
        return slot in SUB_WING_SLOTS and "SS" in role.proficient_positions
    if stage == "ss_semiproficient":
        return slot in SUB_WING_SLOTS and "SS" in role.semiproficient_positions
    raise ValueError(f"Unknown vacancy stage: {stage}")


class GameplanBuilder:
    def __init__(self, history, roles_by_pos, formation, candidate_observer=None):
        self.history = history
        self.roles_by_pos = roles_by_pos
        self.formation = list(formation)
        self.observer = candidate_observer
        self.all_roles = all_roles_of(roles_by_pos)
        self.starters = []
        self.subs = []
        self.assignments = {}
        self.used_numbers = set()
        self.used_ids = set()
        self.recent_soft_reserved = set()
        self.unselected_after_jerseys = []
        self.sub_vacancies_before_starter_fill = []

    def build(self):
        self.starters, self.subs = choose_initial_lineup(self.formation, self.roles_by_pos, self.observer)
        if not all_unique(self.starters + self.subs):
            raise RuntimeError("Internal error: duplicate player_id selected.")
        self.resolve_jersey_failures()
        self.drop_players_without_jerseys()
        self.fill_starter_vacancies()
        self.fill_sub_vacancies()
        self.upgrade_subs()
        self.swap_fill_sub_vacancies()
        self.upgrade_subs()
        self.fill_wing_ss_vacancies()
        starters, subs = self.assignment_rows()
        wildcards = self.pick_wildcards(starters, subs)
        numbers = [a.jersey for a in starters + subs + wildcards if a is not None]
        if len(numbers) != len(set(numbers)):
            raise RuntimeError("Duplicate jersey number in drafted squad")
        return starters, subs, wildcards

    def lineup_ids(self):
        return {p.player_id for p in self.starters + self.subs if p is not None}

    def lineup_players(self):
        return [p for p in self.starters + self.subs if p is not None]

    def starter_ids(self):
        return {p.player_id for p in self.starters if p is not None}

    def subs_on_main_position(self):
        return {p.player_id for i, p in enumerate(self.subs) if p is not None and p.position == self.formation[i]}

    def open_sub_slots(self):
        return [i for i, p in enumerate(self.subs) if p is None]

    def open_starter_slots(self):
        return [i for i, p in enumerate(self.starters) if p is None]

    def renumber(self):
        self.assignments, self.used_numbers = assign_jerseys(self.history, self.formation, self.starters, self.subs)

    def best_starter_replacement(self, slot, used_ids, excluded_ids):
        for stage, want_standard in STARTER_STAGES:
            candidates = [
                r for r in self.all_roles
                if r.player_id not in excluded_ids
                and usable_or_on_bench(r, used_ids, self.subs)
                and want_standard == is_standard(r)
                and plays_slot(r, slot, stage)
            ]
            if candidates:
                report_candidates(self.observer, candidates, slot, f"starter_replacement_{stage}")
                return best_rated(candidates)
        return None

    def replace_first_unnumbered_starter(self, starter_excluded):
        for i, p in enumerate(self.starters):
            if p is None or p.player_id in self.assignments:
                continue
            excluded = starter_excluded.setdefault(i, set())
            excluded.add(p.player_id)
            replacement = self.best_starter_replacement(self.formation[i], self.used_ids - {p.player_id}, excluded)
            if replacement is not None:
                moved_from = find_player_index(self.subs, replacement.player_id)
                if moved_from is not None:
                    self.subs[moved_from] = None
            self.starters[i] = replacement
            return True
        return False

    def replace_unnumbered_subs(self, sub_excluded):
        changed = False
        for i, p in enumerate(self.subs):
            if p is None or p.player_id in self.assignments:
                continue
            excluded = sub_excluded.setdefault(i, set())
            excluded.add(p.player_id)
            others = self.used_ids - {p.player_id}
            replacement = next_candidate_for_sub(
                self.formation[i], self.roles_by_pos, others, excluded, self.subs, self.observer
            )
            if replacement is not None and replacement.player_id in others:
                existing_idx = find_player_index(self.subs, replacement.player_id)
                if existing_idx is not None:
                    existing = self.subs[existing_idx]
                    if existing is not None and existing.rating >= replacement.rating:
                        replacement = None
                    else:
                        self.subs[existing_idx] = None
            self.subs[i] = replacement
            if replacement is not None:
                self.used_ids.add(replacement.player_id)
            changed = True
        return changed

    def resolve_jersey_failures(self, max_attempts=50):
        starter_excluded = {}
        sub_excluded = {}
        for _attempt in range(max_attempts):
            self.recent_soft_reserved = recent_reserved_numbers(self.history, self.starters + self.subs)
            self.renumber()
            self.used_ids = self.lineup_ids()
            if not self.replace_first_unnumbered_starter(starter_excluded):
                if not self.replace_unnumbered_subs(sub_excluded):
                    break
            self.used_ids = self.lineup_ids()
            refill_empty_subs(self.formation, self.subs, self.used_ids, sub_excluded, self.roles_by_pos, self.observer)

    def drop_players_without_jerseys(self):
        self.renumber()
        self.used_ids = self.lineup_ids()
        for lineup in (self.starters, self.subs):
            for i, p in enumerate(lineup):
                if p is not None and p.player_id not in self.assignments:
                    lineup[i] = None
                    self.used_ids.discard(p.player_id)
        self.unselected_after_jerseys = [r for r in self.all_roles if r.player_id not in self.used_ids]

    def vacancy_candidates(self, slot, stage, want_standard, allow_from_subs):
        pool = self.all_roles if allow_from_subs else self.unselected_after_jerseys
        bench_ids = {sp.player_id for sp in self.subs if sp is not None}
        eligible = []
        for r in pool:
            if r.player_id in self.used_ids and (not allow_from_subs or r.player_id not in bench_ids):
                continue
            if is_standard(r) != want_standard:
                continue
            if not vacancy_stage_matches(slot, r, stage):
                continue
            if stage != "main" and preferred_card_for_slot(self.all_roles, r.player_id, slot) is not None:
                continue
            eligible.append(r)
        return eligible

    def fill_vacancies(self, vacant_indices, target, stage, want_standard, blocked_numbers, allow_from_subs,
                       swap_protected_ids=None, allow_swap=True):
        section = "starter" if target is self.starters else "sub"
        if swap_protected_ids is None:
            swap_protected_ids = self.starter_ids()
        while True:
            open_slots = [i for i in vacant_indices if target[i] is None]
            if not open_slots:
                break
            best = None
            best_rating = -1e18
            number_failed = []
            for i in open_slots:
                slot = self.formation[i]
                eligible = self.vacancy_candidates(slot, stage, want_standard, allow_from_subs)
                report_candidates(self.observer, eligible, slot, f"{section}_vacancy_{stage}")
                for r in eligible:
                    number = choose_jersey_for_player(
                        self.history, r, self.used_numbers, self.assignments, blocked_numbers,
                        fallback_reserved=self.recent_soft_reserved,
                    )
                    reassignment = None
                    if number is None and r.recent and allow_swap:
                        number, reassignment = try_free_jersey_via_swap(
                            self.history, r, self.used_numbers, self.assignments, self.lineup_players(),
                            protected_ids=swap_protected_ids,
                        )
                    if number is None:
                        number_failed.append((r, slot))
                        continue
                    if r.rating > best_rating:
                        best = (i, r, number, reassignment)
                        best_rating = r.rating

            for failed_role, failed_slot in number_failed:
                if failed_role.rating >= best_rating:
                    report_candidates(self.observer, [failed_role], failed_slot,
                                      f"{section}_vacancy_{stage}_number_conflict")
            if best is None:
                break

            slot_idx, player, number, reassignment = best
            report_candidates(self.observer, [player], self.formation[slot_idx], f"{section}_vacancy_{stage}_selected")
            moved_from = find_player_index(self.subs, player.player_id)
            if moved_from is not None and allow_from_subs:
                self.subs[moved_from] = None
            if reassignment:
                holder_id, alternate = reassignment
                self.assignments[holder_id] = alternate
            target[slot_idx] = player
            self.used_ids.add(player.player_id)
            self.assignments[player.player_id] = number
            self.used_numbers.clear()
            self.used_numbers.update(self.assignments.values())
            if target is self.starters and blocked_numbers is not None:
                blocked_numbers.add(number)

    def fill_starter_vacancies(self):
        self.sub_vacancies_before_starter_fill = self.open_sub_slots()
        blocked = {self.assignments[p.player_id] for p in self.starters
                   if p is not None and p.player_id in self.assignments}
        for stage, want_standard in STARTER_STAGES:
            self.fill_vacancies(self.open_starter_slots(), self.starters, stage, want_standard, blocked,
                                allow_from_subs=True)
            self.used_ids = self.lineup_ids()

    def fill_sub_vacancies(self):
        self.fill_vacancies(
            self.sub_vacancies_before_starter_fill, self.subs, "main", False, None, allow_from_subs=False,
            swap_protected_ids=self.starter_ids() | self.subs_on_main_position(),
        )
        self.used_ids = self.lineup_ids()
        for stage, want_standard in SUB_VACANCY_STAGES:
            self.fill_vacancies(
                self.open_sub_slots(), self.subs, stage, want_standard, None, allow_from_subs=False,
                swap_protected_ids=self.starter_ids() | self.subs_on_main_position(),
            )
            self.used_ids = self.lineup_ids()

    def fill_wing_ss_vacancies(self):
        for stage, want_standard in WING_SS_VACANCY_STAGES:
            self.fill_vacancies(
                self.open_sub_slots(), self.subs, stage, want_standard, None, allow_from_subs=False,
                swap_protected_ids=self.starter_ids() | self.subs_on_main_position(), allow_swap=False,
            )
            self.used_ids = self.lineup_ids()

    def upgrade_subs(self):
        changed = True
        while changed:
            changed = False
            reserved = recent_reserved_numbers(self.history, self.starters + self.subs)
            for i, p in enumerate(self.subs):
                if p is None:
                    continue
                slot = self.formation[i]
                candidates = sorted(
                    (c for c in self.all_roles
                     if c.player_id not in self.used_ids
                     and c.position == slot
                     and is_standard(c) == is_standard(p)
                     and c.rating > p.rating),
                    key=lambda r: r.rating, reverse=True,
                )
                report_candidates(self.observer, candidates, slot, "sub_upgrade")
                for candidate in candidates:
                    old_number = self.assignments.get(p.player_id)
                    number = choose_jersey_for_player(
                        self.history, candidate, self.used_numbers, self.assignments, None, fallback_reserved=reserved
                    )
                    if number is None or number == old_number:
                        continue
                    report_candidates(self.observer, [candidate], slot, "sub_upgrade_selected")
                    self.assignments.pop(p.player_id, None)
                    if old_number is not None:
                        self.used_numbers.discard(old_number)
                    self.used_ids.discard(p.player_id)
                    self.subs[i] = candidate
                    self.assignments[candidate.player_id] = number
                    self.used_numbers.add(number)
                    self.used_ids.add(candidate.player_id)
                    changed = True
                    break

    def best_sub_replacement(self, slot, used_ids, used_numbers, assignments, exclude_ids):
        for stage, want_standard in MATCH_STAGES:
            eligible = [
                r for r in self.all_roles
                if r.player_id not in used_ids
                and r.player_id not in exclude_ids
                and want_standard == is_standard(r)
                and plays_slot(r, slot, stage)
            ]
            report_candidates(self.observer, eligible, slot, f"sub_replacement_{stage}")
            best_player, best_number, best_rating = None, None, -1e18
            for r in eligible:
                number = choose_jersey_for_player(self.history, r, used_numbers, assignments, None)
                if number is not None and r.rating > best_rating:
                    best_player, best_number, best_rating = r, number, r.rating
            if best_player is not None:
                return best_player, best_number
        return None, None

    def sub_holding_number(self, number):
        for j, sp in enumerate(self.subs):
            if sp is not None and self.assignments.get(sp.player_id) == number:
                return j, sp
        return None, None

    def best_number_swap(self):
        best_swap = None
        best_rating = -1e18
        for vacant_idx in self.open_sub_slots():
            vacant_slot = self.formation[vacant_idx]
            for stage, want_standard in MATCH_STAGES:
                eligible = [
                    c for c in self.all_roles
                    if c.player_id not in self.used_ids
                    and want_standard == is_standard(c)
                    and plays_slot(c, vacant_slot, stage)
                ]
                report_candidates(self.observer, eligible, vacant_slot, f"sub_swap_{stage}")
                for candidate in eligible:
                    insert_card = preferred_card_for_slot(self.all_roles, candidate.player_id, vacant_slot, candidate)
                    if stage != "main" and insert_card.position == vacant_slot:
                        continue
                    displace_rating = player_max_rating(self.all_roles, candidate.player_id)
                    for number in self.history.preference_order(insert_card):
                        holder_idx, holder = self.sub_holding_number(number)
                        if holder is None or holder.recent:
                            continue
                        if holder.position == self.formation[holder_idx] or holder.rating > displace_rating:
                            continue
                        trial_assignments = dict(self.assignments)
                        trial_assignments.pop(holder.player_id, None)
                        trial_assignments[insert_card.player_id] = number
                        replacement, replacement_number = self.best_sub_replacement(
                            self.formation[holder_idx],
                            (self.used_ids - {holder.player_id}) | {insert_card.player_id},
                            set(self.used_numbers),
                            trial_assignments,
                            exclude_ids={insert_card.player_id, holder.player_id},
                        )
                        if replacement is None or replacement.rating < holder.rating:
                            continue
                        if displace_rating > best_rating:
                            best_rating = displace_rating
                            best_swap = (vacant_idx, insert_card, number, holder_idx, holder,
                                         replacement, replacement_number)
                if best_swap is not None:
                    return best_swap
        return best_swap

    def swap_fill_sub_vacancies(self):
        while self.open_sub_slots():
            swap = self.best_number_swap()
            if swap is None:
                break
            vacant_idx, candidate, number, holder_idx, holder, replacement, replacement_number = swap
            report_candidates(self.observer, [candidate], self.formation[vacant_idx], "sub_swap_selected")
            report_candidates(self.observer, [replacement], self.formation[holder_idx], "sub_swap_replacement_selected")
            self.subs[vacant_idx] = candidate
            self.subs[holder_idx] = replacement
            self.used_ids.discard(holder.player_id)
            self.used_ids.add(candidate.player_id)
            self.used_ids.add(replacement.player_id)
            self.assignments.pop(holder.player_id, None)
            self.assignments[candidate.player_id] = number
            self.assignments[replacement.player_id] = replacement_number
            self.used_numbers = set(self.assignments.values())

    def assignment_rows(self):
        rows = []
        for lineup in (self.starters, self.subs):
            section = []
            for slot, p in zip(self.formation, lineup):
                jersey = self.assignments.get(p.player_id) if p is not None else None
                section.append(None if jersey is None else Assignment(slot=slot, player=p, jersey=jersey))
            rows.append(section)
        return rows

    def pick_wildcards(self, starters, subs):
        used_ids = {a.player.player_id for a in starters + subs if a is not None}
        pool = [r for r in self.all_roles if r.player_id not in used_ids]
        max_wildcards = 1 + sum(1 for a in starters + subs if a is None)
        wildcards = []
        used_numbers = set(self.used_numbers)
        for candidate in sorted(pool, key=lambda r: r.rating, reverse=True):
            if len(wildcards) >= max_wildcards:
                break
            if candidate.player_id in used_ids:
                continue
            report_candidates(self.observer, [candidate], "WILD", "wildcard")
            most_recent, prefs = self.history.preferences(candidate)
            number = None
            if candidate.recent and most_recent is not None and most_recent not in used_numbers:
                number = most_recent
            if number is None:
                number = next((n for n in prefs if n not in used_numbers), None)
            if number is not None:
                wildcards.append(Assignment(slot="WILD", player=candidate, jersey=number))
                used_numbers.add(number)
                used_ids.add(candidate.player_id)
        return wildcards
