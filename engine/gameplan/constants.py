from functools import lru_cache

SUB_WING_SLOTS = frozenset({"LWF", "RWF"})
NON_STANDARD = frozenset({"epic", "bigtime", "showtime", "highlight"})

MATCH_STAGES = (
    ("main", False),
    ("main", True),
    ("proficient", False),
    ("proficient", True),
    ("semiproficient", False),
    ("semiproficient", True),
)


def is_standard(role):
    return _standard_type(role.card_type)


@lru_cache(maxsize=None)
def _standard_type(card_type):
    return card_type.strip().lower() not in NON_STANDARD


def card_priority(card_type):
    kind = card_type.lower()
    if kind in ("epic", "bigtime"):
        return 0
    if kind == "showtime":
        return 1
    if kind == "highlight":
        return 2
    return 3


def plays_slot(role, slot, stage):
    if stage == "main":
        return role.position == slot
    if stage == "proficient":
        return slot in role.proficient_positions
    if stage == "semiproficient":
        return slot in role.semiproficient_positions
    return False
