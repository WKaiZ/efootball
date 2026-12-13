from gameplan.builder import build_gameplan
from gameplan.formation import choose_formation
from gameplan.jerseys import JerseyHistory
from gameplan.models import DraftedSquad

SQUADS_PER_GROUP = {"contender": 4, "challenger": 3, "backup": 2, "reserve": 1}
SQUAD_NAMES = ["First", "Second", "Third", "Fourth"]


def squad_count(group):
    return SQUADS_PER_GROUP.get(group, 1)


def squad_card_keys(squad):
    return {
        (a.player.player_id, a.player.position)
        for a in squad.starters + squad.substitutes + squad.wildcards
        if a is not None
    }


def exclude_cards(roles_by_pos, used_cards):
    remaining = {}
    for pos, roles in roles_by_pos.items():
        kept = [r for r in roles if (r.player_id, r.position) not in used_cards]
        if kept:
            remaining[pos] = kept
    return remaining


def draft_squad(history, roles_by_pos, candidate_observer=None):
    formation, plan = choose_formation(history, roles_by_pos)
    if candidate_observer is not None:
        plan = build_gameplan(history, roles_by_pos, formation, candidate_observer)
    return DraftedSquad(formation, *plan)


def draft_squads(conn, roles_by_pos, group, candidate_observer=None):
    history = JerseyHistory(conn)
    squads = [draft_squad(history, roles_by_pos, candidate_observer)]
    remaining = roles_by_pos
    while len(squads) < squad_count(group):
        remaining = exclude_cards(remaining, squad_card_keys(squads[-1]))
        squads.append(draft_squad(history, remaining, candidate_observer))
    return squads
