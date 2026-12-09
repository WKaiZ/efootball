import json
import os
import re
import unicodedata
from datetime import date
from pathlib import Path

import cachedb
from common import runlock

ALIASES_PATH = Path(__file__).resolve().parents[1] / "data" / "club_aliases.json"
ALIAS_MIN_PLAYERS = 2

GENERIC = {
    "fc", "cf", "sc", "ac", "afc", "cfc", "sk", "fk", "nk", "hnk", "gnk", "cd", "ud", "sd", "rc", "rcd", "ss",
    "ssc", "us", "as", "asd", "ca", "ec", "se", "cr", "club", "clube", "de", "del", "da", "do", "dos", "das",
    "di", "la", "le", "les", "el", "al", "the", "of", "and", "y", "e", "royal", "r", "kv", "kaa", "krc", "kas",
    "vfb", "vfl", "tsg", "sv", "bv", "fsv", "spvgg", "calcio", "futebol", "football", "futbol", "foot", "sport",
    "sports", "sportif", "sporting", "sad", "spa", "plc", "bk", "if", "ik", "ff", "aik", "cs", "csd", "ks",
    "mks", "gks", "pfc", "osc", "ogc", "aj", "sco", "stade", "olympique", "racing", "association", "sfc",
    "city", "town", "county",
    "ii", "b", "reserves", "jong", "ksv", "kfc", "kvc", "sint", "sankt", "st", "gb", "vv",
    "esporte", "esportiva", "esportivo", "sociedade", "associacao", "asociacion", "associazione", "sportiva",
    "sportivo", "fodbold", "fotball", "fussball", "voetbal", "fotbal", "spor", "kulubu", "klub",
    "deportivo", "deportiva", "acf",
}
SPONSORS = {"rams", "medipol", "arca", "corendon", "fraport", "tav", "yukatel", "atakas", "bitexen", "ikas",
            "zecorner", "tumosan", "hesapcom", "mondihome", "vavacars"}
FULL_NAMES = {
    "deportivo": "Deportivo de La Coruña", "rc deportivo": "Deportivo de La Coruña",
    "tapatio": "Deportivo Guadalajara", "rayo cantabria": "Racing Santander",
}
RESERVE = {"ii", "iii", "b", "c", "reserve", "reserves", "reserva", "reservas", "res", "jong", "youth", "juniors",
           "primavera", "castilla", "nxt", "academy", "akademie", "amateure"}
COLOUR_CODE = re.compile(r"[A-Z]{1,4}")
REAL_SUFFIX = {t for t in GENERIC | RESERVE if len(t) <= 4} - {"b", "gb", "r", "c"}
LEFT_WINDOW_DAYS = 730
KEEP_TOGETHER = {("manchester", "city"), ("manchester", "united")}
EXONYMS = {
    "munchen": "munich", "koln": "cologne", "lisboa": "lisbon", "milano": "milan", "torino": "turin",
    "napoli": "naples", "sevilla": "seville", "wien": "vienna", "praha": "prague", "kobenhavn": "copenhagen",
    "bruxelles": "brussels", "brussel": "brussels", "moskva": "moscow", "kiev": "kyiv", "genova": "genoa",
    "firenze": "florence", "roma": "rome", "internazionale": "inter", "athens": "athina", "atenas": "athina",
    "beograd": "belgrade", "zvezda": "crvena", "red": "crvena", "star": "crvena", "piraeus": "peiraios",
    "tottenham": "spurs", "hotspur": "spurs", "wolverhampton": "wolves", "olympiacos": "olympiakos",
}
UNKNOWN = ("retired", "without club", "vereinslos", "karriereende", "unknown", "career break", "pause",
           "no club", "free agent", "dream team", "event team")


def fold(text):
    s = unicodedata.normalize("NFKD", text or "").lower()
    s = s.translate(str.maketrans({"æ": "ae", "ø": "o", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "ı": "i"}))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"(?<![\w.])((?:\w\.){2,})", lambda m: m.group(1).replace(".", ""), s)
    s = re.sub(r"(?<=\w)['’`](?=\w)", "", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def is_unknown(club):
    f = fold(club)
    return not f or not re.search(r"[a-z]", f) or any(u in f for u in UNKNOWN)


def raw_tokens(club):
    out = [EXONYMS.get(t, t) for t in fold(club).split()
           if not re.fullmatch(r"u\d{2}|\d+", t) and t not in RESERVE]
    kept = [t for t in out if t not in SPONSORS]
    return kept if any(t not in GENERIC for t in kept) else out


def tokens(club):
    raw = raw_tokens(club)
    core = [t for t in raw if t not in GENERIC and len(t) > 2]
    for pair in KEEP_TOGETHER:
        if all(p in raw for p in pair):
            core = list(dict.fromkeys(core + list(pair)))
    return core or [t for t in raw if len(t) > 1] or raw


def _token_match(a, b):
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return len(short) >= 4 and long.startswith(short)


def _covered(short, long):
    used = set()
    for t in short:
        hit = next((i for i, u in enumerate(long) if i not in used and _token_match(t, u)), None)
        if hit is None:
            return None
        used.add(hit)
    return used


def made_up(club):
    words = (club or "").split()
    while len(words) >= 3 and fold(words[-1]) in REAL_SUFFIX and fold(words[-1]) in RESERVE:
        words = words[:-1]
    return len(words) >= 2 and bool(COLOUR_CODE.fullmatch(words[-1])) and fold(words[-1]) not in REAL_SUFFIX


def _initials(club):
    return "".join(t[0] for t in raw_tokens(club) if t not in {"de", "del", "da", "do", "of", "the", "and"})


def _abbreviation(a, b):
    fa, fb = fold(a).replace(" ", ""), fold(b).replace(" ", "")
    for short, other in ((fa, b), (fb, a)):
        if 2 <= len(short) <= 5 and len(raw_tokens(other)) >= 2 and short == _initials(other):
            return True
    return False


_aliases = None


def aliases():
    global _aliases
    if _aliases is None:
        try:
            with open(ALIASES_PATH, encoding="utf-8") as f:
                _aliases = {fold(k): v for k, v in json.load(f).items()}
        except (OSError, ValueError):
            _aliases = {}
    return _aliases


def _stripped(club):
    return " ".join(t for t in fold(club).split() if t not in RESERVE)


def _core_key(club):
    return " ".join(t for t in fold(club).split() if t not in RESERVE and t not in GENERIC)


def alias_for(club):
    table = aliases()
    return table.get(fold(club)) or table.get(_stripped(club))


def canonical(club):
    known = alias_for(club)
    if known:
        return known
    return FULL_NAMES.get(fold(club)) or FULL_NAMES.get(_stripped(club)) or FULL_NAMES.get(_core_key(club)) or club


def save_alias(card_club, tm_club):
    with runlock.section("club alias"):
        return _save_alias(card_club, tm_club)


def _save_alias(card_club, tm_club):
    global _aliases
    try:
        with open(ALIASES_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if any(fold(k) == fold(card_club) for k in data):
        return False
    data[card_club] = tm_club
    tmp = str(ALIASES_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(data.items(), key=lambda kv: fold(kv[0]))), f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, ALIASES_PATH)
    _aliases = None
    return True


def age_matches(card_age, tm_age):
    if None in (card_age, tm_age):
        return None
    return abs(int(card_age) - int(tm_age)) <= 1


def _tokens_match(a, b):
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return None
    short, long = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    used = _covered(short, long)
    return used is not None and (len(used) == len(long) or 0 in used or made_up(a) or made_up(b))


PARTICLES = {"de", "del", "da", "do", "dos", "das", "di", "of", "the", "and", "y", "e"}


def _strip_initials(abbr, words):
    i = 0
    for letter in abbr:
        while i < len(words) and words[i] in PARTICLES:
            i += 1
        if i >= len(words) or words[i][0] != letter:
            return None
        i += 1
    return words[i:]


def _leading_abbreviation(a, b):
    for x, y in ((a, b), (b, a)):
        wx, wy = fold(x).split(), fold(y).split()
        if len(wx) < 2 or not 2 <= len(wx[0]) <= 4:
            continue
        rest = _strip_initials(wx[0], wy)
        if rest and _tokens_match(" ".join(wx[1:]), " ".join(rest)):
            return True
    return False


def _squashed(club):
    return "".join(t for t in raw_tokens(club) if t not in GENERIC)


def same_club(a, b):
    if is_unknown(a) or is_unknown(b):
        return None
    a, b = canonical(a), canonical(b)
    verdict = _tokens_match(a, b)
    if verdict is None:
        return None
    squashed = _squashed(a)
    joined = len(squashed) >= 6 and squashed == _squashed(b)
    return verdict or joined or _abbreviation(a, b) or _leading_abbreviation(a, b)


def _shown(club):
    return club if club and not is_unknown(club) else "unknown"


def evidence(card_club, tm_club):
    verdict = same_club(card_club, tm_club)
    sign = "=" if verdict else "?" if verdict is None else "!="
    return verdict, f"club {_shown(card_club)} {sign} {_shown(tm_club)}"


def recent_departures(history, today=None, window=LEFT_WINDOW_DAYS):
    today = today or date.today()
    out = []
    for h in history or []:
        try:
            left = date.fromisoformat(str(h.get("left", ""))[:10])
        except ValueError:
            continue
        if 0 <= (today - left).days <= window and h.get("club"):
            out.append((h["club"], left))
    return out


def evidence_with_history(card_club, tm_club, loan_from=None, history=None, today=None):
    verdict, ev = evidence(card_club, tm_club)
    if verdict:
        return verdict, ev
    if loan_from and same_club(card_club, loan_from):
        return True, f"club {_shown(card_club)} = {loan_from} (parent club; on loan at {_shown(tm_club)})"
    if is_unknown(card_club):
        return verdict, ev
    for club, left in recent_departures(history, today):
        if same_club(card_club, club):
            return True, f"club {_shown(card_club)} = {club} (left {left.isoformat()[:7]})"
    return verdict, ev


def place_part(club):
    words = (club or "").split()
    return " ".join(words[:-1]) if made_up(club) else club


def _home(club):
    words = (club or "").split()
    while len(words) >= 3 and fold(words[-1]) in REAL_SUFFIX and fold(words[-1]) in RESERVE:
        words = words[:-1]
    return fold(" ".join(words[:-1]))


def club_clash(a, b):
    if is_unknown(a) or is_unknown(b):
        return False
    fake_a, fake_b = made_up(a), made_up(b)
    if fake_a and fake_b:
        return _home(a) != _home(b)
    if fake_a or fake_b:
        return False
    return same_club(a, b) is False


def _load_candidates():
    return cachedb.alias_candidates_all()


def _write_candidates(data):
    cachedb.alias_candidates_replace(dict(sorted(data.items(), key=lambda kv: fold(kv[0]))))


def _club_groups(players):
    groups = []
    for p in players:
        for club in p["clubs"]:
            if not any(_tokens_match(club, g) for g in groups):
                groups.append(club)
    return groups


def alias_verdict(players):
    if len(players) < ALIAS_MIN_PLAYERS:
        return "pending", None
    shared = [g for g in _club_groups(players) if all(any(_tokens_match(g, c) for c in p["clubs"]) for p in players)]
    if len(shared) == 1:
        return "save", shared[0]
    return ("ambiguous" if shared else "conflict"), shared


def _describe(players):
    return "; ".join(f"TM {p['tm']} (cards {', '.join(p['cards'])}): {' / '.join(p['clubs'])}" for p in players)


def vote_alias(card_club, card_id, tm_pid, real_clubs):
    real_clubs = [c for c in dict.fromkeys(real_clubs) if c and not is_unknown(c)]
    if is_unknown(card_club) or not real_clubs:
        return None, None
    data = _load_candidates()
    key = _key(data, card_club)
    players = data.get(key, [])
    votes = [p for p in players if p.get("by") != "club"]
    entry = next((p for p in votes if p["tm"] == str(tm_pid)), None)
    if entry is None:
        entry = {"tm": str(tm_pid), "cards": [], "clubs": real_clubs}
        players.append(entry)
        votes.append(entry)
    entry["clubs"] = real_clubs
    if str(card_id) not in entry["cards"]:
        entry["cards"].append(str(card_id))
    verdict, club = alias_verdict(votes)
    known = alias_for(card_club)
    if known:
        data.pop(key, None)
        _write_candidates(data)
        return "exists", f"alias {card_club} = {known} already exists"
    if verdict == "save":
        save_alias(card_club, club)
        data.pop(key, None)
        _write_candidates(data)
        return "saved", f"learned alias {card_club} = {club} ({len(votes)} players agree: {_describe(votes)})"
    data[key] = players
    _write_candidates(data)
    if verdict == "pending":
        return "pending", f"alias {card_club} = {' / '.join(real_clubs)} pending ({len(votes)} of {ALIAS_MIN_PLAYERS} players)"
    if verdict == "ambiguous":
        return "ambiguous", f"alias {card_club} not saved: players share several clubs {' / '.join(club)} ({_describe(votes)})"
    return "conflict", f"alias conflict for {card_club}, nothing saved: {_describe(votes)}"


def _key(data, card_club):
    return next((k for k in data if fold(k) == fold(card_club)), card_club)


def record_club_match(card_club, card_id, tm_pid, club):
    if not made_up(card_club) or alias_for(card_club) or not club or is_unknown(club):
        return False
    data = _load_candidates()
    key = _key(data, card_club)
    players = data.setdefault(key, [])
    entry = next((p for p in players if p.get("by") == "club" and p["tm"] == str(tm_pid)), None)
    if entry is None:
        entry = {"tm": str(tm_pid), "cards": [], "clubs": [], "by": "club"}
        players.append(entry)
    before = json.dumps(entry, sort_keys=True)
    entry["clubs"] = [club]
    if str(card_id) not in entry["cards"]:
        entry["cards"].append(str(card_id))
    if json.dumps(entry, sort_keys=True) == before:
        return False
    _write_candidates(data)
    return True


def club_ties(card_club):
    known = alias_for(card_club)
    ties = [{"club": known, "by": "alias"}] if known else []
    for p in _load_candidates().get(_key(_load_candidates(), card_club), []):
        if p.get("by") == "club" and p.get("clubs"):
            ties.append({"club": p["clubs"][0], "by": "club", "tm": p["tm"], "cards": p["cards"]})
    return ties


def tie_conflict(card_club, real_clubs):
    real = [c for c in real_clubs if c and not is_unknown(c)]
    other = [t for t in club_ties(card_club) if not any(_tokens_match(t["club"], c) for c in real)]
    if not other:
        return None
    if any(t["by"] == "alias" for t in other):
        return f"{card_club} is an alias of {other[0]['club']}"
    groups = {}
    for t in other:
        groups.setdefault(t["club"], []).append(f"TM {t['tm']} (cards {', '.join(t['cards'])})")
    shown = "; ".join(f"{club}: {', '.join(v)}" for club, v in groups.items())
    return f"{card_club} already tied by club matches to {shown}"


def drop_vote(card_club, tm_pid):
    data = _load_candidates()
    key = _key(data, card_club)
    players = data.get(key)
    if not players:
        return False
    kept = [p for p in players if p.get("by") == "club" or p["tm"] != str(tm_pid)]
    if len(kept) == len(players):
        return False
    if kept:
        data[key] = kept
    else:
        data.pop(key)
    _write_candidates(data)
    return True
