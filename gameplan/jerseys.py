from gameplan.constants import SUB_WING_SLOTS, card_priority, is_standard


class JerseyHistory:
    def __init__(self, conn):
        self.conn = conn
        self._numbers = {}
        self._most_worn = {}
        self._newest_first = {}

    def numbers(self, player_id):
        if player_id not in self._numbers:
            rows = self.conn.execute(
                "SELECT number FROM jersey WHERE player_id = ? ORDER BY idx ASC", (player_id,)
            ).fetchall()
            self._numbers[player_id] = tuple(int(row[0]) for row in rows)
        return self._numbers[player_id]

    def most_recent(self, player_id):
        numbers = self.numbers(player_id)
        return numbers[0] if numbers else None

    def most_worn(self, player_id):
        if player_id not in self._most_worn:
            self._most_worn[player_id] = tuple(_by_wear_count(self.numbers(player_id)))
        return self._most_worn[player_id]

    def newest_first(self, player_id):
        if player_id not in self._newest_first:
            self._newest_first[player_id] = tuple(dict.fromkeys(self.numbers(player_id)))
        return self._newest_first[player_id]

    def preferences(self, role):
        if role.card_type.lower() == "epic":
            prefs = self.most_worn(role.player_id)
        else:
            prefs = self.newest_first(role.player_id)
        return self.most_recent(role.player_id), prefs

    def preference_order(self, role):
        most_recent, prefs = self.preferences(role)
        ordered = []
        if role.recent and most_recent is not None:
            ordered.append(most_recent)
        for number in prefs:
            if number not in ordered:
                ordered.append(number)
        return ordered


def _by_wear_count(numbers):
    counts = {}
    first_seen = {}
    for idx, number in enumerate(numbers):
        counts[number] = counts.get(number, 0) + 1
        first_seen.setdefault(number, idx)
    return [n for n, _ in sorted(counts.items(), key=lambda kv: (-kv[1], first_seen[kv[0]], kv[0]))]


def recent_reserved_numbers(history, players):
    reserved = set()
    for p in players:
        if p is not None and p.recent:
            most_recent = history.most_recent(p.player_id)
            if most_recent is not None:
                reserved.add(most_recent)
    return reserved


def choose_jersey_for_player(history, p, used_numbers, assignments, blocked_numbers, fallback_reserved=None):
    if p is None:
        return None
    blocked = blocked_numbers if blocked_numbers is not None else set()
    if p.player_id in assignments:
        number = assignments[p.player_id]
        return None if number in blocked else number
    most_recent, prefs = history.preferences(p)
    if p.recent and most_recent is not None and most_recent not in used_numbers and most_recent not in blocked:
        return most_recent
    for pref_idx, number in enumerate(prefs):
        if number in used_numbers or number in blocked:
            continue
        if pref_idx > 0 and not p.recent and fallback_reserved and number in fallback_reserved:
            continue
        return number
    return None


def _blocked_by_other_first_choice(players, prefs_map, assignments, p, pref_idx, number):
    if pref_idx == 0:
        return False
    tier = card_priority(p.card_type)
    for other in players:
        if other.player_id == p.player_id or other.player_id in assignments:
            continue
        if card_priority(other.card_type) != tier:
            continue
        other_prefs = prefs_map.get(other.player_id, [])
        if other_prefs and other_prefs[0] == number:
            return True
    return False


def assign_group_jerseys(history, players, used_numbers, assignments):
    most_recent_map = {}
    prefs_map = {}
    for p in players:
        if p.player_id not in most_recent_map:
            most_recent_map[p.player_id], prefs_map[p.player_id] = history.preferences(p)

    for p in sorted(players, key=lambda r: -r.rating):
        if p.player_id in assignments or not p.recent:
            continue
        most_recent = most_recent_map.get(p.player_id)
        if most_recent is not None and most_recent not in used_numbers:
            assignments[p.player_id] = most_recent
            used_numbers.add(most_recent)

    tiers = {0: [], 1: [], 2: [], 3: []}
    for p in players:
        if p.player_id not in assignments:
            tiers[card_priority(p.card_type)].append(p)

    for tier in range(4):
        for p in sorted(tiers[tier], key=lambda r: -r.rating):
            if p.player_id in assignments:
                continue
            for pref_idx, number in enumerate(prefs_map.get(p.player_id, [])):
                if number in used_numbers:
                    continue
                if _blocked_by_other_first_choice(players, prefs_map, assignments, p, pref_idx, number):
                    continue
                assignments[p.player_id] = number
                used_numbers.add(number)
                break


def jersey_groups(formation, starters, subs):
    starter_main_nonstd, starter_prof_nonstd = [], []
    starter_main_std, starter_prof_std = [], []
    for slot, p in zip(formation, starters):
        if p is None:
            continue
        if p.position == slot:
            (starter_main_std if is_standard(p) else starter_main_nonstd).append(p)
        else:
            (starter_prof_std if is_standard(p) else starter_prof_nonstd).append(p)

    sub_nonstd, sub_ss_main_nonstd, sub_std, sub_ss_prof_nonstd = [], [], [], []
    for slot, p in zip(formation, subs):
        if p is None:
            continue
        if is_standard(p):
            sub_std.append(p)
        elif slot in SUB_WING_SLOTS and p.position == "SS":
            sub_ss_main_nonstd.append(p)
        elif slot in SUB_WING_SLOTS and p.position != slot and "SS" in (p.proficient_positions or []):
            sub_ss_prof_nonstd.append(p)
        else:
            sub_nonstd.append(p)

    return [
        starter_main_nonstd,
        starter_prof_nonstd,
        starter_main_std,
        starter_prof_std,
        sub_nonstd,
        sub_ss_main_nonstd,
        sub_std,
        sub_ss_prof_nonstd,
    ]


def assign_jerseys(history, formation, starters, subs):
    used_numbers = set()
    assignments = {}
    for group in jersey_groups(formation, starters, subs):
        if group:
            assign_group_jerseys(history, group, used_numbers, assignments)
    return assignments, used_numbers
