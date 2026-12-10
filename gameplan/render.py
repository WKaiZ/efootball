import unicodedata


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


def _row(slot, assignment):
    if assignment is None:
        return (slot, None, None, None, None)
    p = assignment.player
    return (assignment.slot, p.name, p.position, p.rating, assignment.jersey)


def format_squad(starter_asg, sub_asg, wildcard_asgs, slots, *, starters_only=False):
    lines = ["Starters:"]
    lines += [_row(slot, a) for slot, a in order_cb_pairs_by_rating(list(zip(slots, starter_asg)))]
    if starters_only:
        return lines
    lines += ["", "Substitutes:"]
    lines += [_row(slot, a) for slot, a in order_cb_pairs_by_rating(list(zip(slots, sub_asg)))]
    lines += ["", "Wildcard:"]
    lines += [_row(a.slot, a) for a in wildcard_asgs] or [_row("WILD", None)]
    return lines


def squad_lines(squads, group, squad_names=("First", "Second", "Third")):
    if len(squads) > 1:
        lines = []
        for i, (slots, st, sb, wc) in enumerate(squads):
            if i:
                lines.append("")
            lines.extend([f"{squad_names[i]} Squad", ""])
            lines.extend(format_squad(st, sb, wc, slots))
        return lines
    slots, st, sb, wc = squads[0]
    return format_squad(st, sb, wc, slots, starters_only=group == "reserve")


def display_width(text):
    return sum(0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def render_lines(lines):
    width = max((display_width(x[1]) for x in lines if isinstance(x, tuple) and x[1]), default=0)
    width = max(width, len("PLAYER"))
    out = []
    for line in lines:
        if not isinstance(line, tuple):
            out.append(line)
            if line.endswith(":"):
                out.append(f"  {'SLOT':<6}{'PLAYER':<{width + 2}}{'POS':<5}{'RATING':>6}  NO.")
            continue
        slot, name, pos, rating, number = line
        if name is None:
            out.append(f"  {slot:<6}VACANT")
        else:
            pad = " " * (width + 2 - display_width(name))
            out.append(f"  {slot:<6}{name}{pad}{pos:<5}{rating:>6.2f}  #{number}")
    return out


def render_squads(squads, group):
    return "\n".join(render_lines(squad_lines(squads, group))) + "\n"
