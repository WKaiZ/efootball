import re
import unicodedata
from itertools import zip_longest

SECTIONS = ("starters", "substitutes", "wildcard")
DIVIDER = "│"
TITLE = re.compile(r"^(\w+) SQUAD\b")
PLACE = re.compile(r"^(?P<slot>[A-Z]{2,4})\s+(?:VACANT|(?P<player>\S.*?)\s+(?P<position>[A-Z]{2,3})\s+"
                   r"(?P<rating>\d+\.\d+)\s+#(?P<number>\d+))$")


def display_width(text):
    return sum(0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text, width):
    return text + " " * (width - display_width(text))


def _half(row, width):
    if row is None:
        return ""
    if row["player"] is None:
        return f"{row['slot']:<6}VACANT"
    return f"{row['slot']:<6}{_pad(row['player'], width)}  {row['position']:<5}{row['rating']:>6.2f}  #{row['number']}"


def dump(rows):
    width = max([display_width(row["player"]) for row in rows if row["player"]] + [len("PLAYER")])
    half = 6 + width + 2 + 5 + 6 + 2 + 3
    heading = f"{'SLOT':<6}{_pad('PLAYER', width)}  {'POS':<5}{'RATING':>6}  NO."
    blocks = []
    for squad in dict.fromkeys(row["squad"] for row in rows):
        parts = {section: [row for row in rows if (row["squad"], row["section"]) == (squad, section)]
                 for section in SECTIONS}
        title = f"{squad.upper()} SQUAD "
        lines = [title + "═" * (2 * half + 7 - len(title)), "",
                 f"  {'STARTERS':<{half}}  {DIVIDER}  SUBSTITUTES", f"  {heading:<{half}}  {DIVIDER}  {heading}"]
        for left, right in zip_longest(parts["starters"], parts["substitutes"]):
            lines.append(f"  {_pad(_half(left, width), half)}  {DIVIDER}  {_half(right, width)}")
        lines += ["", "  WILDCARD", *(f"  {_half(row, width)}" for row in parts["wildcard"])]
        blocks.append("\n".join(line.rstrip() for line in lines) + "\n")
    return "\n\n".join(blocks)


def _place(text, squad, section):
    found = PLACE.match(text)
    if not found:
        raise ValueError(f"squad file: cannot read '{text}'")
    row = {"squad": squad, "section": section, **found.groupdict()}
    if row["player"] is not None:
        row.update(rating=float(row["rating"]), number=int(row["number"]))
    return row


def parse(text):
    rows, squad, wildcards = [], None, False
    for line in text.splitlines():
        title = TITLE.match(line)
        if title:
            squad, wildcards = title[1].lower(), False
            continue
        halves = [half.strip() for half in line.split(DIVIDER)]
        if halves[0] == "WILDCARD":
            wildcards = True
        if halves[0] in ("", "STARTERS", "WILDCARD") and not any(halves[1:]) or halves[0] == "STARTERS" \
                or halves[0].startswith("SLOT "):
            continue
        sections = ("wildcard",) if wildcards else SECTIONS
        rows += [_place(half, squad, section) for half, section in zip(halves, sections) if half]
    order = {name: i for i, name in enumerate(dict.fromkeys(row["squad"] for row in rows))}
    return sorted(rows, key=lambda row: (order[row["squad"]], SECTIONS.index(row["section"])))
