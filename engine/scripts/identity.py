import re
from datetime import date

import cardfetch
import clubs

ROSTER_URL = "https://www.transfermarkt.com/-/kader/verein/{club}/saison_id/{season}/plus/1"
ROSTER_SEASONS = 3
HEIGHT_TOLERANCE = 7
NAME_WORD_LENGTH = 4

TM_POSITIONS = {
    "goalkeeper": ({"GK"}, set()),
    "centre-back": ({"CB"}, {"DMF"}),
    "left-back": ({"LB", "LWB"}, {"LMF"}),
    "right-back": ({"RB", "RWB"}, {"RMF"}),
    "defensive midfield": ({"DMF"}, {"CMF", "CB"}),
    "central midfield": ({"CMF"}, {"DMF", "AMF"}),
    "attacking midfield": ({"AMF"}, {"CMF", "SS"}),
    "left midfield": ({"LMF"}, {"LWF", "AMF", "LB"}),
    "right midfield": ({"RMF"}, {"RWF", "AMF", "RB"}),
    "left winger": ({"LWF", "LMF"}, {"RWF", "AMF", "SS"}),
    "right winger": ({"RWF", "RMF"}, {"LWF", "AMF", "SS"}),
    "second striker": ({"SS"}, {"CF", "AMF"}),
    "centre-forward": ({"CF"}, {"SS"}),
    "defender": ({"CB", "LB", "RB"}, set()),
    "midfield": ({"DMF", "CMF", "AMF", "LMF", "RMF"}, set()),
    "midfielder": ({"DMF", "CMF", "AMF", "LMF", "RMF"}, set()),
    "attack": ({"CF", "SS", "LWF", "RWF"}, set()),
    "striker": ({"CF", "SS", "LWF", "RWF"}, set()),
}


def tm_positions(tm_pos):
    return TM_POSITIONS.get((tm_pos or "").strip().lower())


def position_fits(tm_pos, fp, pos):
    fits = tm_positions(tm_pos)
    if fits is None:
        return None
    core, extended = fits
    return bool(core & card_positions(fp, pos)) or pos in extended


def _text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node is not None else ""


def player_rows(html):
    from bs4 import BeautifulSoup
    table = BeautifulSoup(html or "", "html.parser").select_one("table.items")
    body = table.find("tbody") if table else None
    if body is None:
        return None
    links = ((tr, tr.select_one("td.hauptlink a[href*='/profil/spieler/']"))
             for tr in body.find_all("tr", recursive=False))
    return [(tr, link, m.group(1)) for tr, link in links
            if link and (m := re.search(r"/spieler/(\d+)", link.get("href", "")))]


def centimetres(match):
    return int(match.group(1)) * 100 + int(match.group(2))


def row_height(text):
    tall = re.fullmatch(r"(\d)[,.](\d{2})\s*m", text)
    return centimetres(tall) if tall else None


def parse_roster(html):
    players = player_rows(html)
    if players is None:
        return None
    out = []
    for tr, link, pid in players:
        p = {"pid": pid, "name": _text(link)}
        rows = tr.select("table.inline-table tr")
        if len(rows) > 1:
            p["pos"] = _text(rows[1])
        number = tr.select_one("div.rn_nummer")
        if number and _text(number).isdigit():
            p["number"] = int(_text(number))
        cells = tr.find_all("td", recursive=False)
        for td in cells:
            text = _text(td)
            born = re.match(r"^(\d{2})/(\d{2})/(\d{4})", text) or re.match(r"^([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", text)
            if born and "born" not in p:
                p["born"] = _iso(born)
            tall = row_height(text)
            if tall is not None:
                p["height"] = tall
            if text in ("right", "left", "both"):
                p["foot"] = text
        club = tr.select_one("a[href*='/startseite/verein/'][title]")
        if club:
            p["club"] = club.get("title", "").strip()
        out.append(p)
    return out


_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                       "Dec"), start=1)}


def _iso(m):
    a, b, year = m.groups()
    if a.isdigit():
        day, month = int(a), int(b)
    else:
        month, day = _MONTHS.get(a, 0), int(b)
    return f"{int(year):04d}-{month:02d}-{day:02d}" if 1 <= month <= 12 else f"{int(year):04d}"


def birth_year(born):
    m = re.match(r"(\d{4})", born or "")
    return int(m.group(1)) if m else None


def tm_age(born, today=None):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", born or "")
    if not m:
        return None
    today = today or date.today()
    y, mo, d = (int(x) for x in m.groups())
    return today.year - y - ((today.month, today.day) < (mo, d))


def season_ids(today=None, count=ROSTER_SEASONS):
    year = (today or date.today()).year
    return [year - i for i in range(count)]


def merge_rosters(pages):
    merged = {}
    for season, players in sorted(pages, key=lambda x: -x[0]):
        for p in players or []:
            if p["pid"] not in merged:
                merged[p["pid"]] = {**p, "season": season}
            else:
                for k, v in p.items():
                    merged[p["pid"]].setdefault(k, v)
    return list(merged.values())


def names_fit(names, tm_name):
    return any(cardfetch.names_match(n, tm_name) for n in names)


def by_name(roster, names, card_age=None, ref_year=None):
    hits = []
    for p in roster:
        if not names_fit(names, p["name"]):
            continue
        by = birth_year(p.get("born"))
        if card_age is not None and by is not None and ref_year and abs(card_age - (ref_year - by)) > 1:
            continue
        hits.append(p)
    return hits


def is_full_name(name):
    return sum(len(word) > 1 for word in cardfetch.norm(name).split()) > 1


def _name_words(name):
    words = cardfetch.norm(name).split()
    spelled = [re.sub(r"(.)\1+", r"\1", word) for word in [*words, *map("".join, zip(words, words[1:]))]]
    return {word for word in spelled if len(word) >= NAME_WORD_LENGTH}


def _only(players, *tests):
    for test in tests:
        if len(players) > 1:
            players = [p for p in players if test(p)] or players
    return players[0] if len(players) == 1 else None


def national_card_player(roster, names, fp, pos):
    full = [n for n in names if is_full_name(n)]
    words = set().union(*(_name_words(n) for n in names))

    def identical(p):
        return any(3 in (cardfetch.name_score(n, p["name"]), cardfetch.loose_score(n, p["name"])) for n in full)

    def same_year(p):
        return birth_year(p.get("born")) == fp["by"]

    def plays(p):
        return position_fits(p.get("pos"), fp, pos) is True

    def can_play(p):
        return plays(p) or position_fits(p.get("pos"), {"prof": fp.get("semi", [])}, pos) is True

    def full_match(p):
        return is_full_name(p["name"]) and names_fit(full, p["name"])

    named = [p for p in by_name(roster, names, fp["age"], fp["year"]) if full_match(p) or plays(p)]
    if named:
        return _only(named, identical, same_year, plays), "name and age agree"
    same_name = [p for p in roster if identical(p)]
    if same_name:
        return _only(same_name, plays), "identical name, the only one there, though the age differs"
    partial = [p for p in roster if same_year(p) and can_play(p) and words & _name_words(p["name"])]
    return _only(partial), "part of the name, birth year and position agree"


def card_positions(fp, pos):
    return {pos, *fp.get("prof", [])}


def all_positions(fp, pos):
    return {pos, *fp.get("prof", []), *fp.get("semi", [])}


def by_fingerprint(roster, fp, pos, ref_year, exclude=()):
    age, height, foot = fp.get("age"), fp.get("height"), (fp.get("foot") or "").lower()
    if age is None or not ref_year:
        return None, [], "card has no efHUB age"
    if foot not in ("left", "right"):
        return None, [], "card has no efHUB foot"
    cands = []
    for p in roster:
        if p["pid"] in exclude:
            continue
        by = birth_year(p.get("born"))
        if by is None or ref_year - by != age:
            continue
        tm_foot = (p.get("foot") or "").lower()
        if tm_foot in ("left", "right") and tm_foot != foot:
            continue
        if position_fits(p.get("pos"), fp, pos) is False:
            continue
        gap = None if height is None or p.get("height") is None else abs(height - p["height"])
        if gap is not None and gap > HEIGHT_TOLERANCE:
            continue
        cands.append(p)
    if not cands:
        return None, [], f"no {ref_year - age}-born player on the national squad pages fits"
    if len(cands) == 1:
        return cands[0], cands, None
    shown = ", ".join(f"{p['name']} ({p.get('born', '?')}, {p.get('height', '?')} cm)" for p in cands[:4])
    return None, cands, f"several national squad players fit: {shown}"


def roster_conflict(p, fp, pos):
    if not fp or position_fits(p.get("pos"), fp, pos) is not False:
        return None
    height, tm_height = fp.get("height"), p.get("height")
    if height is None or tm_height is None or abs(height - tm_height) <= HEIGHT_TOLERANCE:
        return None
    return (f"squad page lists {p.get('pos')} at {tm_height} cm; the card is {pos} at {height} cm")


def describe(p):
    bits = [f"born {p.get('born', '?')}"]
    if p.get("height"):
        bits.append(f"{p['height'] / 100:.2f} m")
    if p.get("foot"):
        bits.append(p["foot"])
    if p.get("pos"):
        bits.append(p["pos"])
    return f"{p['name']} ({', '.join(bits)})"


def fp_text(fp):
    return (f"age {fp.get('age')}, {fp.get('height')} cm, {fp.get('weight')} kg, {fp.get('foot') or '?'} foot, "
            f"weak foot {fp.get('wf_usage')}/{fp.get('wf_acc')}")


PLAYER_KEYS = ("by", "height", "foot")
WEIGHT_TOLERANCE = 2


def same_player(a, b, strict=True):
    if not all(a.get(k) is not None and a.get(k) == b.get(k) for k in PLAYER_KEYS):
        return False
    if a.get("weight") is None or b.get("weight") is None or abs(a["weight"] - b["weight"]) > WEIGHT_TOLERANCE:
        return False
    if clubs.club_clash(a.get("club"), b.get("club")):
        return False
    return not strict or all(a.get(k) is not None and a.get(k) == b.get(k) for k in ("wf_usage", "wf_acc"))


def positions_compatible(fa, pa, fb, pb):
    return pa in all_positions(fb, pb) or pb in all_positions(fa, pa)
