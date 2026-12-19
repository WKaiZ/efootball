import difflib
import re

from common import playerfile, squadfile

CARD_NAMES = ("Standard", "Highlight", "Showtime", "Epic", "BigTime")
OLD_POOL_ROW = re.compile(
    r"^\s*(?P<name>[^,\[\]]+?),\s*(?P<pos>[A-Z]+),\s*(?P<rating>[\d.]+),\s*"
    r"(?:(?P<recent>True|False),\s*)?(?P<card>[A-Za-z]+),\s*"
    r"\[(?P<prof>[^\]]*)\],\s*\[(?P<semi>[^\]]*)\]")
OLD_SQUAD_ROWS = (
    re.compile(
        r"^\s*\[(?P<slot>[A-Z]+)\]\s+(?P<name>.+?)\s+\((?P<pos>[A-Z]+)\)\s+"
        r"rating\s+(?P<rating>[\d.]+)\s+#(?P<num>\d+)\s*$"),
    re.compile(
        r"^\s*(?P<slot>[A-Z]{2,4})\s+(?P<name>\S.*?)\s+(?P<pos>[A-Z]{2,3})\s+"
        r"(?P<rating>\d+(?:\.\d+)?)\s+#(?P<num>\d+)\s*$"),
)
OLD_VACANT = re.compile(r"^\s*\[?(?P<slot>[A-Z]{2,4})\]?\s+VACANT\s*$")
OLD_SQUAD_HEADER = re.compile(r"^\s*(first|second|third|fourth) squad\s*$", re.I)


def canon_card(card):
    for name in CARD_NAMES:
        if card.lower() == name.lower():
            return name
    close = difflib.get_close_matches(card, CARD_NAMES, n=1, cutoff=0.75)
    return close[0] if close else card


def _is_csv(text):
    return text.lstrip("\ufeff \n").lower().startswith("name,")


def _words(text):
    return re.sub(r"\s+", " ", text.strip())


def pool_rows(text):
    if _is_csv(text):
        return [{"name": row["name"], "pos": row["position"], "rating": row["rating"], "card": row["card_type"],
                 "recent": row["recent"], "prof": row["proficient_positions"], "semi": row["semiproficient_positions"]}
                for row in playerfile.scan(text)[0]]
    return [{"name": _words(m["name"]), "pos": m["pos"], "rating": float(m["rating"]), "card": canon_card(m["card"]),
             "recent": m["recent"] == "True", "prof": re.sub(r"\s+", "", m["prof"]), "semi": re.sub(r"\s+", "", m["semi"])}
            for m in map(OLD_POOL_ROW.match, text.splitlines()) if m]


def _place(squad, section, slot):
    return {"squad": squad, "section": section, "slot": slot, "name": None, "pos": None, "rating": None, "number": None}


def _old_squad_rows(text):
    rows, squad, section = [], "first", None
    for line in text.splitlines():
        header = OLD_SQUAD_HEADER.match(line)
        if header:
            squad, section = header[1].lower(), None
            continue
        found = next((name for name in squadfile.SECTIONS if line.strip().lower().startswith(name)), None)
        if found:
            section = found
            continue
        vacant = OLD_VACANT.match(line)
        if vacant:
            rows.append(_place(squad, section, vacant["slot"]))
            continue
        m = next(filter(None, (rx.match(line) for rx in OLD_SQUAD_ROWS)), None)
        if m:
            rows.append({**_place(squad, section, m["slot"]), "name": m["name"].strip(), "pos": m["pos"],
                         "rating": float(m["rating"]), "number": int(m["num"])})
    return rows


def squad_rows(text):
    if squadfile.DIVIDER in text:
        return [{**_place(row["squad"], row["section"], row["slot"]), "name": row["player"], "pos": row["position"],
                 "rating": row["rating"], "number": row["number"]} for row in squadfile.parse(text)]
    return _old_squad_rows(text)
