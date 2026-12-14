from datetime import date

import cardfetch
import efhub
from common import runlock
from jersey_fetch.names import player_name_alias_variants
from jersey_fetch.players_file import local_position_role
from standard.cards import cached_data_only, current_cards, efhub_entry
from standard.data import CARD_CACHE_PATH, CARD_NAMES_PATH
from standard.write import atomic_bytes, json_bytes, read_bytes, update_card_cache, update_card_names


ESPN_TIERS = (
    ("exact name", lambda want, got: cardfetch.name_score(want, got) == 3),
    ("name tokens", lambda want, got: _full_tokens_match(want, got)),
    ("loose name", lambda want, got: cardfetch.loose_score(want, got) == 3),
    ("phonetic name", lambda want, got: cardfetch.name_score(want, got) == 1),
)


def _full_tokens_match(want, got):
    a, b = cardfetch.norm(want).split(), cardfetch.norm(got).split()
    if not a or not b or any(len(t) == 1 for t in a + b):
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return cardfetch._tokens_match(short, long)


def espn_match_names(aliases):
    clean = [a for a in sorted(aliases) if cardfetch.norm(a) and all(len(t) > 1 for t in cardfetch.norm(a).split())]
    multi = [a for a in clean if len(cardfetch.norm(a).split()) > 1]
    return multi or clean or sorted(aliases)


def _surname(name):
    tokens = cardfetch.norm(name).split()
    return tokens[-1] if tokens else ""


def espn_search_terms(names):
    ordered = sorted(names, key=lambda n: (-len(n.split()), n))
    terms = ordered + [_surname(n) for n in ordered if len(_surname(n)) >= 4]
    return list(dict.fromkeys(terms))


def _espn_hits(cards, names):
    people = {}
    for c in cards:
        if c["type"] == "Standard":
            group = people.setdefault(cardfetch.base_id(c["id"]), {})
            group.setdefault(c["id"], c)
    for how, test in ESPN_TIERS:
        hits = {b: list(cs.values()) for b, cs in people.items()
                if any(test(n, c["name"]) for n in names for c in cs.values())}
        if hits:
            return how, hits
    return None, {}


def _espn_weak(cards, names):
    return sorted({f"{c['name']} #{c['id']} {c['pos']}" for c in cards if c["type"] == "Standard"
                   and any(cardfetch.loose_score(_surname(n), c["name"]) >= 1 for n in names)})


def _card_roles(card, entry=None):
    roles = {local_position_role(card["pos"])}
    if entry:
        roles |= {local_position_role(p) for p in entry["prof"] + entry["semi"]}
    return roles - {None}


def espn_lookup(country, espn_player, existing_names, nation_cards):
    names = espn_match_names(espn_player["aliases"])
    names += sorted({v for n in names for v in player_name_alias_variants(country, n)} - set(names))
    role = espn_player.get("role")
    base = {"espn": names[0], "role": role, "jersey": espn_player.get("jersey"), "names": names}
    for row_name in existing_names:
        if any(test(n, row_name) for n in names for _how, test in ESPN_TIERS[:3]):
            return {**base, "outcome": "existing",
                    "reason": f"name matches existing row '{row_name}' (ESPN match failed; check aliases or role)"}
    sources = [("nation Standard list", lambda: current_cards(country, nation_cards))]
    sources += [(f"name search '{t}'",
                 lambda t=t: current_cards(country, cardfetch.cached_search(t, None, "standard")[0]))
                for t in espn_search_terms(names)]
    weak, searched = [], []
    def selectable(cards):
        out = []
        for c in cards:
            try:
                if not cached_data_only(c) and not efhub.data_only(
                        efhub.cached_entry(c["id"], ovr=c["ovr"], pos=c.get("pos"), need_status=True)):
                    out.append(c)
            except efhub.Blocked:
                raise
            except efhub.EfhubError:
                out.append(c)
        return out

    for where, load in sources:
        cards = load()
        searched.append(where)
        how, hits = _espn_hits(cards, names)
        if hits:
            hits = {b: cs for b, cs in ((b, selectable(cs)) for b, cs in hits.items()) if cs}
        if not hits:
            weak += _espn_weak(cards, names)
            continue
        fits = {b: cs for b, cs in hits.items() if not role or any(role in _card_roles(c) for c in cs)}
        if not fits and role:
            fits = {b: cs for b, cs in hits.items() if any(role in _card_roles(c, efhub_entry(c)) for c in cs)}
        label = ", ".join(sorted(f"{c['name']} #{c['id']} {c['pos']}" for cs in hits.values() for c in cs))
        if not fits:
            return {**base, "outcome": "role", "reason": f"{where}, {how}: {label}; card positions do not fit "
                                                          f"ESPN role {role}"}
        if len(fits) > 1 or len(next(iter(fits.values()))) > 1:
            label = ", ".join(sorted(f"{c['name']} #{c['id']} {c['pos']}" for cs in fits.values() for c in cs))
            return {**base, "outcome": "ambiguous", "reason": f"{where}, {how}: {label}"}
        card = next(iter(fits.values()))[0]
        entry = efhub_entry(card)
        if role and role not in _card_roles(card, entry):
            return {**base, "outcome": "role", "reason": f"{where}, {how}: {label}; card positions do not fit "
                                                          f"ESPN role {role}"}
        return {**base, "outcome": "add", "card": card, "rating": round(float(entry["rating"]), 2),
                "prof": list(entry["prof"]), "semi": list(entry["semi"]), "how": how, "where": where}
    if weak:
        return {**base, "outcome": "ambiguous",
                "reason": "no confident name match; possible: " + "; ".join(dict.fromkeys(weak))
                          + " (add an alias to confirm)"}
    return {**base, "outcome": "none", "reason": "no Standard card on pesdb (" + ", ".join(searched) + ")"}


def espn_row(p):
    return (f"{p['name']}, {p['pos']}, {p['rating']:.2f}, True, Standard, "
            f"{efhub.format_positions(p['prof'])}, {efhub.format_positions(p['semi'])}")


def seed_espn_caches(country, added, out=print):
    if not added:
        return
    with runlock.section(f"seed_espn_caches {country}"):
        _seed_espn_caches(country, added, out)


def _seed_espn_caches(country, added, out=print):
    raw_cache, raw_names = read_bytes(CARD_CACHE_PATH), read_bytes(CARD_NAMES_PATH)
    cache, stats, seeded = update_card_cache(country, [], added, raw_cache, date.today().isoformat())
    names, alias_added, notes = update_card_names(country, added, raw_names)
    atomic_bytes(CARD_CACHE_PATH, json_bytes(cache, bool(raw_cache) and raw_cache.endswith(b"\n")))
    if alias_added:
        atomic_bytes(CARD_NAMES_PATH, json_bytes(names, raw_names is None or raw_names.endswith(b"\n")))
    for key, entry, how in seeded:
        out(f"  {'cache':<10} {how} {key} #{entry['id']} {entry['rating']}")
    for a in alias_added:
        out(f"  {'names':<10} added {a}")
    for note in notes:
        out(f"  {'names':<10} {note}")
