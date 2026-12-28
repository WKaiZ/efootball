import sys
from itertools import zip_longest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import squadfile
from common.squadfile import display_width
from gameplan.snapshot import snapshot_from_rows

SECTIONS = (("starters", "Starters"), ("substitutes", "Substitutes"), ("wildcards", "Wildcard"))
NONE = "none"
RED, GREEN, RESET = "\033[1;31m", "\033[1;32m", "\033[0m"


def section_rows(squad, section):
    rows = squad.get(section) or []
    if section == "wildcards":
        return [("WILD", player) for player in rows]
    return [(row["slot"], row["occupant"]) for row in rows]


def same_card(a, b):
    return a and b and (a["name"], a["position"]) == (b["name"], b["position"])


def pair_rows(before, after):
    before, after = list(enumerate(before)), list(enumerate(after))
    pairs = []
    for matches in (
        lambda old, new: old[0] == new[0] and same_card(old[1], new[1]),
        lambda old, new: old[0] == new[0],
        lambda old, new: True,
    ):
        for new in list(after):
            old = next((row for row in before if matches(row[1], new[1])), None)
            if old is not None:
                before.remove(old)
                after.remove(new)
                pairs.append((new[0], old[1], new[1]))
    pairs += [(index, None, row) for index, row in after]
    pairs += [(index, row, None) for index, row in before]
    return [(old, new) for _index, old, new in sorted(pairs, key=lambda pair: pair[0])]


def describe(player):
    if player is None:
        return "VACANT"
    return f"{player['name']} ({player['position']} {player['rating']:.2f}) #{player['jersey']}"


def slot_label(old, new):
    if old and new and old[0] != new[0]:
        return f"{old[0]}→{new[0]}"
    return (new or old)[0]


def squad_changes(previous, current):
    old_squads, new_squads = (snapshot_from_rows(squadfile.parse(text), [], strict=False)["squads"]
                              for text in (previous, current))
    several = max(len(old_squads), len(new_squads)) > 1
    changes = []
    for old_squad, new_squad in zip_longest(old_squads, new_squads, fillvalue={}):
        name = new_squad.get("name") or old_squad.get("name")
        for section, title in SECTIONS:
            rows = []
            for old, new in pair_rows(section_rows(old_squad, section), section_rows(new_squad, section)):
                was, now = describe(old and old[1]), describe(new and new[1])
                if was != now:
                    rows.append((slot_label(old, new), was, now))
            if rows:
                changes.append((f"{name} Squad · {title}" if several else title, rows))
    return changes


def tactic_changes(previous, current):
    old_squads, new_squads = squadfile.tactics(previous), squadfile.tactics(current)
    squads = list(dict.fromkeys([*new_squads, *old_squads]))
    changes = []
    for squad in squads:
        rows = []
        for label in squadfile.TACTICS:
            old, new = ([value for name, value in found.get(squad, ()) if name == label and value != NONE]
                        for found in (old_squads, new_squads))
            rows += [(label, was, now) for was, now in zip_longest(old, new, fillvalue=NONE) if was != now]
        if rows:
            changes.append((f"{squad.title()} Squad · Tactics" if len(squads) > 1 else "Tactics", rows))
    return changes


def format_changes(changes, color=False):
    def paint(text, code):
        return f"{code}{text}{RESET}" if color and text not in ("VACANT", NONE) else text

    rows = [row for _title, section in changes for row in section]
    slot_width = max((len(slot) for slot, _was, _now in rows), default=0)
    was_width = max((display_width(was) for _slot, was, _now in rows), default=0)
    lines = []
    for title, section in changes:
        lines.append(f"  {title}")
        for slot, was, now in section:
            padding = " " * (was_width - display_width(was))
            lines.append(f"    {slot:<{slot_width}}  {paint(was, RED)}{padding}  →  {paint(now, GREEN)}")
    return lines


def main():
    previous, current = (Path(path).read_text(encoding="utf-8") for path in sys.argv[1:3])
    color = sys.stdout.isatty()
    changes = squad_changes(previous, current)
    print("\n".join(format_changes(changes, color)) if changes else "  No squad changes.")
    if "--squads-only" in sys.argv:
        return
    tactics = tactic_changes(previous, current)
    print("\n".join(format_changes(tactics, color)) if tactics else "  No manager, captain or Link-Up changes.")


if __name__ == "__main__":
    main()
