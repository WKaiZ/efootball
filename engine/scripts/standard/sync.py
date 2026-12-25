import re
from datetime import date

import cardfetch
import clubs
import efhub
import identity
import standard_numbers
from efootball_build import card_key
from jersey_fetch.names import normalize_name
from standard.cards import current_cards, efhub_rating, main_position, positions_change, split_csv
from standard.data import file_names, load_aliases, load_card_cache, load_standard_rows, set_player_name
from standard.matching import (
    approx_check, club_check, identity_gate, identity_refused, match_card, pick_new_name, row_player, settle_by_club
)


ACTIONS = ("remove", "relink", "rating", "link", "unresolved", "ok")


def clash_by_rating(country, row, cards, base):
    seen, uniq = set(), []
    for c in cards:
        if c["id"] not in seen:
            seen.add(c["id"])
            uniq.append(c)
    level = int(float(row["rating"]))
    picks = [c for c in uniq if c["ovr"] == level]
    how = f"OVR {level}"
    if len(picks) != 1:
        exact = []
        for c in picks or uniq:
            new, _entry, err = efhub_rating(c)
            if not err and round(new, 2) == round(float(row["rating"]), 2):
                exact.append(c)
        if len(exact) != 1:
            return None
        picks, how = exact, f"efHUB rating {float(row['rating']):.2f}"
    card = picks[0]
    a = _relink_or_link(row, card, None, f"same-name clash, card '{card['name']}' identified by {how}")
    if a["action"] == "unresolved":
        return None
    return clash_rename(country, row, card, a, base["reason"])


def clash_rename(country, row, card, base, why):
    pid_row = row_player(country, row)
    tm_pid, how = standard_numbers.tm_id_for_card_sync(country, card)
    common = {"old_id": base.get("old_id"), "new_id": card["id"]}
    if not tm_pid:
        return _action("unresolved", row, **common,
                       reason=f"same-name clash ({why}); no club-confirmed Transfermarkt id for card #{card['id']} "
                              f"'{card['name']}': {how}")
    if str(tm_pid) == str(pid_row):
        return None
    new, notes = pick_new_name(country, tm_pid, card, row["position"], [row["name"]])
    if not new:
        return _action("unresolved", row, **common,
                       reason=f"same-name clash: card #{card['id']} is Transfermarkt {tm_pid}, not pes.db player "
                              f"{pid_row}, but no free name ({'; '.join(notes)})")
    club = re.search(r"\bclub .*", how or "")
    a = dict(base)
    a["rename"] = {"to": new, "tm_id": str(tm_pid), "from_pid": pid_row, "card_name": card["name"],
                   "club": club.group(0) if club else how,
                   "card": {k: card[k] for k in ("id", "name", "pos", "ovr") if k in card}}
    a["seed"] = True
    a["reason"] = f"{base['reason']}; '{row['name']}' resolves to pes.db player {pid_row}, card is Transfermarkt {tm_pid}"
    return a


def sync_existing(country, out=None, verbose=False):
    rows = load_standard_rows(country)
    cache = load_card_cache()
    aliases = load_aliases(country)
    counts = file_names(country, rows)
    shared = {k for k, n in counts.items() if n > 1}
    lists = {}
    plan = []
    stopped = None
    claimed = {str(e["id"]) for k, e in cache.items() if k.startswith(f"{country}|") and e.get("id")}
    later = []
    for second, batch in enumerate((rows, later)):
        for row in batch:
            if stopped:
                a = _action("unresolved", row, reason=f"not checked: {stopped}")
            else:
                try:
                    if not second and _card_off_list(country, row, cache, lists):
                        later.append(row)
                        continue
                    a = _plan_row(country, row, cache, aliases, lists, shared=shared, claimed=claimed)
                    if a.get("new_id"):
                        claimed.add(str(a["new_id"]))
                except (cardfetch.Unavailable, efhub.Blocked, standard_numbers.Blocked) as exc:
                    site = {cardfetch.Unavailable: "pesdb", efhub.Blocked: "efHUB"}.get(type(exc), "Transfermarkt")
                    stopped = f"{site} unavailable ({exc})"
                    a = _action("unresolved", row, reason=f"not checked: {stopped}")
            plan.append(a)
            if out:
                for line in format_action(a, verbose):
                    out(line)
    return plan


def _card_off_list(country, row, cache, lists):
    hit = cache.get(card_key(country, row["name"], row["position"], "Standard", float(row["rating"]))) or {}
    cid = str(hit.get("id") or "")
    if not cid or hit.get("type", "Standard") != "Standard":
        return False
    cards, _info = _nation_list(country, row["position"], lists)
    return cid not in {c["id"] for c in cards} and not _moved_card(country, cid, row["position"], lists)


def _action(kind, row, **extra):
    return {"action": kind, "line": row["line"], "name": row["name"], "pos": row["position"],
            "rating": round(float(row["rating"]), 2), **extra}


def _nation_list(country, pos, lists):
    if pos not in lists:
        lists[pos] = cardfetch.standard_cards(country, pos)
    cards, info = lists[pos]
    return current_cards(country, cards, pos), info


def tm_name_variants(country, row, query):
    pid = row_player(country, row)
    tm = standard_numbers.club_entry(pid) or {} if pid else {}
    out = []
    for n in (tm.get("name"), tm.get("full_name")):
        if not n:
            continue
        out.append(n)
        toks = n.split()
        if len(toks) > 2:
            out += [f"{toks[0]} {t}" for t in toks[1:]]
    seen = {normalize_name(query)}
    return [n for n in out if not (normalize_name(n) in seen or seen.add(normalize_name(n)))]


def _sources(query, pos, nation_cards, country, row=None):
    yield "nation Standard list", nation_cards, False, query
    for alt in (tm_name_variants(country, row, query) if row else []):
        yield f"nation Standard list under Transfermarkt name '{alt}'", nation_cards, False, alt
    for term in cardfetch.search_terms(query):
        found = cardfetch.cached_search(term, pos, "standard")[0]
        yield f"name search '{term}'", current_cards(country, found, pos), True, query


def _unavailable_old_id(query, pos, old_id):
    for term in cardfetch.search_terms(query):
        for where in (pos, None):
            gone, _info = cardfetch.cached_search(term, where, "unavailable")
            if any(c["id"] == old_id for c in gone):
                return f"old id listed as unavailable (search '{term}')"
    return None


def _unavailable_by_name(country, row, query, pos, rating):
    notes = []
    for term in cardfetch.search_terms(query):
        for where in (pos, None):
            gone, _info = cardfetch.cached_search(term, where, "unavailable")
            found = match_card(gone, query, pos, rating)
            label = f"search '{term}'{' ' + pos if where else ''}"
            if found.get("ambiguous"):
                notes.append(f"unavailable {label}: {found['ambiguous']}")
                continue
            card = found.get("card")
            if not card:
                continue
            ok, ev = club_check(country, row, card)
            if ok is False:
                notes.append(f"unavailable #{card['id']} '{card['name']}' rejected: {ev}")
                continue
            return card, f"unavailable {label}, {found['how']} '{card['name']}'; {ev}", notes
    return None, None, notes


def _rate_cached(country, row, hit, card, card_id, why, query):
    gap = abs(card["ovr"] - int(float(row["rating"])))
    if hit.get("approx") and gap > 1:
        ok, age_ok, ev = approx_check(country, row, card)
        approx = f"the cached id is an approximate match (OVR {card['ovr']} vs {float(row['rating']):.2f})"
        if age_ok is False:
            return {"conflict": f"{why}, but {approx} and the ages conflict, so it is not linked: {ev}"}
        if not ok:
            return _action("unresolved", row, old_id=card_id, reason=f"{why}, but {approx} and not confirmed: {ev}")
        why = f"{why}; approximate cached id confirmed, {ev}"
    a = _rate(row, card, card_id, why, query)
    a["card"] = card
    return a


def _plan_row(country, row, cache, aliases, lists, shared=(), claimed=frozenset()):
    a = _plan_row_by_name(country, row, cache, aliases, lists, shared, claimed)
    cards = a.pop("clash_cards", None)
    if cards:
        a.pop("card", None)
        return clash_by_rating(country, row, cards, a) or a
    if normalize_name(row["name"]) in shared and a["action"] in ("ok", "rating", "link") and a.get("new_id") \
            and not a.get("rename"):
        card = a.pop("card", None)
        if card:
            ok, ev = club_check(country, row, card)
            if ok is False:
                return clash_rename(country, row, card, a, ev) or a
    a.pop("card", None)
    return a


def _plan_row_by_name(country, row, cache, aliases, lists, shared=(), claimed=frozenset()):
    name, pos, rating = row["name"], row["position"], float(row["rating"])
    query = aliases.get(normalize_name(name), name)
    hit = cache.get(card_key(country, name, pos, "Standard", rating)) or {}
    old_id = str(hit["id"]) if hit.get("id") and hit.get("type", "Standard") == "Standard" else None
    nation_cards, info = _nation_list(country, pos, lists)
    weak_hints = []

    by_id = {c["id"]: c for c in nation_cards}
    conflicts, refused, cached_conflict = [], set(), False
    if old_id and old_id in by_id:
        a = _rate_cached(country, row, hit, by_id[old_id], old_id, "cache id on nation Standard list", query)
        if "conflict" not in a:
            return _prefer_best(country, row, a, lists)
        conflicts.append(a["conflict"])
        refused.add(old_id)
        cached_conflict, old_id = True, None
    moved = _moved_card(country, old_id, pos, lists) if old_id and old_id not in by_id else None
    holder = _other_holder(country, cache, old_id, moved["pos"], card_key(country, name, pos, "Standard", rating)) \
        if moved else None
    if holder:
        conflicts.append(f"cached card #{old_id} is now a {moved['pos']} card held by the {holder} row, so this "
                         f"row's cached link was a duplicate")
        refused.add(old_id)
        cached_conflict, old_id, moved = True, None, None
    if moved:
        a = _rate_cached(country, row, hit, moved, old_id, f"cache id on nation Standard {moved['pos']} list", query)
        if "conflict" not in a:
            return _prefer_best(country, row, a, lists)
        conflicts.append(a["conflict"])
        refused.add(old_id)
        cached_conflict, old_id = True, None
    tm_step = True
    for where, cards, searched, q in _sources(query, pos, nation_cards, country, row):
        if searched and tm_step:
            tm_step = False
            a = _by_tm_player(country, row, nation_cards, hit, refused, claimed, old_id)
            if a:
                return _after_conflict(a, "; ".join(conflicts))
        cards = [c for c in cards if c["id"] not in refused]
        if searched and old_id and old_id in {c["id"] for c in cards}:
            card = next(c for c in cards if c["id"] == old_id)
            a = _rate_cached(country, row, hit, card, old_id,
                             f"cache id found by {where} (listed outside nation list)", query)
            if "conflict" not in a:
                return a
            conflicts.append(a["conflict"])
            refused.add(old_id)
            cached_conflict, old_id = True, None
            cards = [c for c in cards if c["id"] not in refused]
        while True:
            conflict = "; ".join(conflicts)
            back = hit if cached_conflict else None
            found = match_card(cards, q, pos, rating)
            if not found.get("card"):
                aged = identity_refused(country, row, found.get("cards") or [], (query,))
                if not aged:
                    break
                for c, ev in aged:
                    conflicts.append(f"#{c['id']} ({where}, '{c['name']}') refused, identity conflict: {ev}")
                    refused.add(c["id"])
                cards = [c for c in cards if c["id"] not in refused]
                continue
            card = found["card"]
            where_how = f"{where}, {found['how']} '{card['name']}'"
            verdict, ev = identity_gate(country, row, card, (query,))
            if verdict == "conflict":
                conflicts.append(f"#{card['id']} ({where_how}) refused, identity conflict: {ev}")
                refused.add(card["id"])
                cards = [c for c in cards if c["id"] not in refused]
                continue
            if verdict != "ok":
                label = "relink to" if old_id else "replacement" if conflict else "new link to"
                a = _action("unresolved", row, old_id=old_id, new_id=card["id"],
                            reason=f"{label} #{card['id']} ({where_how}) not confirmed: {ev}")
                return _after_conflict(a, conflict, back)
            a = _relink_or_link(row, card, old_id, where_how, club=ev)
            a["card"] = card
            return _after_conflict(a, conflict)
        if found.get("cards"):
            picked, ev = settle_by_club(country, row, found["cards"], weak=not found.get("ambiguous"))
            if picked:
                kind = "ambiguous" if found.get("ambiguous") else "weak"
                a = _relink_or_link(row, picked, old_id, f"{where}, {kind} name match settled by club '{picked['name']}'",
                                    club=ev)
                return _after_conflict(a, conflict)
            if found.get("ambiguous"):
                prefix = "ambiguous on nation Standard list" if not searched else f"ambiguous in {where}"
                rejected = ev.startswith("row TM") and " club unknown," not in ev
                clash = found["cards"] if (normalize_name(name) in shared or rejected) and not old_id and not conflict else None
                a = _action("unresolved", row, old_id=old_id, reason=f"{prefix}: {found['ambiguous']}; {ev}",
                            clash_cards=clash)
                return _after_conflict(a, conflict, back)
            weak_hints.append(f"{'nation list' if not searched else where.replace('name search', 'search')}: "
                              f"{found['weak']} ({ev})")

    truncated = " (nation list truncated)" if info.get("truncated") else ""
    others = f"; other players refused: {'; '.join(conflicts)}" if conflicts else ""
    copy = find_copy(country, row, nation_cards, claimed, refused)
    if copy:
        card, why = copy
        a = _relink_or_link(row, card, old_id, f"nation Standard list, '{card['name']}' {why}")
        a["card"] = card
        return _after_conflict(a, "; ".join(conflicts))
    if old_id:
        support = _unavailable_old_id(query, pos, old_id)
        if support:
            brief = f"no Standard {pos} card{truncated} (card #{old_id} listed unavailable)"
            return _action("remove", row, old_id=old_id, brief=brief,
                           reason=f"card #{old_id} not on nation Standard {pos} list{truncated} and no Standard "
                                  f"{pos} card for the player in a cross-nationality name search; {support}{others}")
    reissue = find_reissue(country, row, nation_cards, claimed, cache)
    if reissue:
        card, why = reissue
        gone = f"card #{old_id} is not on the nation Standard {pos} list" if old_id else \
            f"no Standard {pos} card of the player on the nation list"
        return _action("remove", row, old_id=old_id,
                       brief=f"card re-issued as data-only '{card['name']}' #{card['id']} (not selectable)",
                       reason=f"{gone}{truncated}; the game keeps it as data-only card #{card['id']} "
                              f"'{card['name']}' ({why}), which cannot be picked{others}")
    if conflicts:
        hints = f"; possible: {'; '.join(weak_hints)}" if weak_hints else ""
        gone = str(hit["id"]) if cached_conflict else old_id
        return _action("unresolved", row, old_id=gone,
                       reason=f"{'; '.join(conflicts)}; no other Standard {pos} card of the player found{hints}")
    if weak_hints:
        return _action("unresolved", row, old_id=old_id,
                       reason="no confident name match; possible: " + "; ".join(weak_hints)
                       + " (add a card_names.json alias to confirm)")
    if old_id:
        return _action("unresolved", row, old_id=old_id,
                       reason=f"card #{old_id} not found on pesdb under this name, as Standard or unavailable"
                              f"{truncated}; likely a name mismatch, so not removed (add a card_names.json alias)")
    card, why, notes = _unavailable_by_name(country, row, query, pos, rating)
    if card:
        return _action("remove", row, old_id=card["id"],
                       brief=f"no Standard {pos} card{truncated} (unavailable card #{card['id']} '{card['name']}')",
                       reason=f"no cached card id and no Standard {pos} card on the nation list or in a name "
                              f"search; {why}")
    extra = f"; {'; '.join(notes)}" if notes else ""
    return _action("unresolved", row,
                   reason=f"no Standard {pos} card matches the name on the nation list or in a name search, and no "
                          f"unavailable card either (no cached card id, so not removed){extra}")


REISSUE_OVR_GAP = 1


def _row_facts(country, row):
    pid = row_player(country, row)
    if not pid:
        return None, {}
    seen = standard_numbers.ROSTER_FACTS.get(str(pid))
    if seen and seen.get("born"):
        return pid, {"by": identity.birth_year(seen["born"]), "height": seen.get("height"), "foot": seen.get("foot")}
    tm = standard_numbers.club_entry(pid) or {}
    if tm.get("age") is not None and tm.get("t"):
        year = int(tm["t"][:4])
        return pid, {"by_range": (year - tm["age"] - 1, year - tm["age"]), "height": tm.get("height")}
    return pid, {}


def _facts_conflict(fp, facts):
    if fp.get("by") is not None:
        if facts.get("by") is not None and facts["by"] != fp["by"]:
            return f"born {facts['by']} on Transfermarkt, card says {fp['by']}"
        lo_hi = facts.get("by_range")
        if lo_hi and not lo_hi[0] <= fp["by"] <= lo_hi[1]:
            return f"Transfermarkt age implies born {lo_hi[0]}-{lo_hi[1]}, card says {fp['by']}"
    foot = (facts.get("foot") or "").lower()
    if foot in ("left", "right") and (fp.get("foot") or "") in ("left", "right") and foot != fp["foot"]:
        return f"{foot} foot on Transfermarkt, {fp['foot']} on the card"
    if facts.get("height") and fp.get("height") and abs(facts["height"] - fp["height"]) > identity.HEIGHT_TOLERANCE:
        return f"{facts['height']} cm on Transfermarkt, {fp['height']} cm on the card"
    return None


def find_reissue(country, row, nation_cards, claimed, cache):
    level = int(float(row["rating"]))
    cands = [c for c in nation_cards if str(c["id"]) not in claimed and abs(c["ovr"] - level) <= REISSUE_OVR_GAP
             and c.get("type", "Standard") == "Standard" and c["pos"] == row["position"]]
    if not cands:
        return None
    pid, facts = _row_facts(country, row)
    others = {}
    for k, e in cache.items():
        parts = k.split("|")
        if len(parts) >= 4 and parts[0] == country and normalize_name(parts[1]) == normalize_name(row["name"]) and e.get("id") \
                and parts[2] != row["position"]:
            others[str(e["id"])] = {"pid": pid, "name": parts[1], "pos": parts[2], "ovr": e.get("ovr"),
                                    "via": "another row of the player"}
    prof, semi = set(split_csv(row["proficient_positions"])), set(split_csv(row["semiproficient_positions"]))
    found = []
    for c in cands:
        try:
            entry = efhub.cached_entry(c["id"], ovr=c["ovr"], need_positions=True, pos=c["pos"], need_status=True)
        except efhub.Blocked:
            raise
        except efhub.EfhubError:
            continue
        if not efhub.data_only(entry):
            continue
        fp = standard_numbers.card_fp(c)
        if fp is None:
            continue
        conflict = _facts_conflict(fp, facts)
        if conflict:
            continue
        exact = round(fp["rating"], 2) == round(float(row["rating"]), 2) and set(fp["prof"]) == prof \
            and set(fp["semi"]) == semi
        same = next((k for cid, k in others.items() if cid != str(c["id"])
                     and (kfp := standard_numbers._known_fp(cid, k, fp)) and identity.same_player(fp, kfp)), None)
        if exact:
            found.append((c, f"same rating {fp['rating']:.2f} and positions as the row; {identity.fp_text(fp)}"))
        elif same:
            found.append((c, f"same efHUB player as the {same['pos']} card of {same['name']}: {identity.fp_text(fp)}"))
    return found[0] if len(found) == 1 else None


def find_copy(country, row, nation_cards, claimed, refused):
    level = int(float(row["rating"]))
    cands = [c for c in nation_cards if str(c["id"]) not in claimed and c["id"] not in refused
             and abs(c["ovr"] - level) <= REISSUE_OVR_GAP and c.get("type", "Standard") == "Standard"
             and c["pos"] == row["position"]]
    if not cands:
        return None
    pid, facts = _row_facts(country, row)
    if not pid or (facts.get("by") is None and not facts.get("by_range")):
        return None
    prof, semi = set(split_csv(row["proficient_positions"])), set(split_csv(row["semiproficient_positions"]))
    found = []
    for c in cands:
        try:
            entry = efhub.cached_entry(c["id"], ovr=c["ovr"], need_positions=True, pos=c["pos"], need_status=True)
        except efhub.Blocked:
            raise
        except efhub.EfhubError:
            continue
        if efhub.data_only(entry):
            continue
        fp = standard_numbers.card_fp(c)
        if fp is None or _facts_conflict(fp, facts):
            continue
        if round(fp["rating"], 2) == round(float(row["rating"]), 2) and set(fp["prof"]) == prof \
                and set(fp["semi"]) == semi:
            found.append((c, f"same rating {fp['rating']:.2f} and positions as the row, and the card fits "
                             f"Transfermarkt {pid}: {identity.fp_text(fp)}"))
    return found[0] if len(found) == 1 else None


def _cached_lists(country, lists):
    for cards, _info in lists.values():
        yield current_cards(country, cards)
    for hit in cardfetch.list_entries(f"standard|{cardfetch.norm(country)}|").values():
        if cardfetch.list_fresh(hit):
            yield current_cards(country, hit["cards"])


def _by_tm_player(country, row, nation_cards, hit, refused, claimed, old_id):
    pid = row_player(country, row)
    if not pid:
        return None
    own = str(hit.get("id") or "")
    taken = set(refused) | {c for c in claimed if c != own}
    cands = []
    for c in nation_cards:
        e = standard_numbers.load_entry(c["id"]) if c["id"] not in taken else None
        if e and str(e.get("tm_id") or "") == str(pid) and standard_numbers._entry_valid(e):
            cands.append(c)
    if not cands:
        return None
    where = f"nation Standard list, card identified earlier as the row's Transfermarkt player {pid}"
    ev = None
    if len({cardfetch.base_id(c["id"]) for c in cands}) > 1:
        card, ev = settle_by_club(country, row, cands)
        if not card:
            return None
    else:
        card = cands[0]
    a = _relink_or_link(row, card, old_id, f"{where} '{card['name']}'", club=ev)
    a["card"] = card
    return a


def _other_holder(country, cache, card_id, card_pos, own_key):
    for k, e in cache.items():
        parts = k.split("|")
        if k != own_key and parts[0] == country and len(parts) > 2 and parts[2] == card_pos \
                and str(e.get("id")) == str(card_id):
            return f"{parts[1]} {card_pos}"
    return None


def _moved_card(country, card_id, pos, lists):
    for cards in _cached_lists(country, lists):
        for c in cards:
            if c["id"] == card_id and c.get("type", "Standard") == "Standard" and c["pos"] != pos:
                return c
    new = _efhub_main(card_id)
    if not new or new == pos:
        return None
    cards, _info = _nation_list(country, new, lists)
    return next((c for c in cards if c["id"] == card_id and c.get("type", "Standard") == "Standard"), None)


def _efhub_main(card_id):
    try:
        entry = efhub.cached_entry(card_id, need_positions=True)
    except efhub.Blocked:
        raise
    except efhub.EfhubError:
        return None
    return main_position(entry.get("prof"), None)


def _cached_efhub(card):
    e = efhub.load_cache().get(str(int(card["id"])))
    if not e or efhub._entry_due(e, card["ovr"], date.today(), card.get("pos")):
        return None
    if not (isinstance(e.get("prof"), list) and isinstance(e.get("semi"), list)):
        return None
    return e


def _cached_tm_age(country, row):
    pid = row_player(country, row)
    if not pid or not str(pid).isdigit():
        return None
    return (standard_numbers.club_entry(pid) or {}).get("age")


def _prefer_best(country, row, a, lists):
    card = a.get("card")
    if a["action"] == "unresolved" or not card or a.get("new_rating") is None:
        return a
    mine = _cached_efhub(card)
    if not mine:
        return a
    best, best_entry, tm_age = None, None, False
    seen = {card["id"]}
    for cards in _cached_lists(country, lists):
        for c in cards:
            if c["id"] in seen or c.get("type", "Standard") != "Standard" or c["pos"] != card["pos"] \
                    or cardfetch.norm(c["name"]) != cardfetch.norm(card["name"]):
                continue
            seen.add(c["id"])
            e = _cached_efhub(c)
            if not e or None in (e.get("age"), mine.get("age")) or not clubs.age_matches(e["age"], mine["age"]):
                continue
            if tm_age is False:
                tm_age = _cached_tm_age(country, row)
            if tm_age is not None and not clubs.age_matches(e["age"], tm_age):
                continue
            if round(float(e["rating"]), 2) > round(float(best_entry["rating"] if best else a["new_rating"]), 2):
                best, best_entry = c, e
    if not best:
        return a
    b = _relink_entry(row, best, a.get("new_id"), best_entry,
                      f"higher-rated Standard card of the same player (#{a.get('new_id')} is "
                      f"{a['new_rating']:.2f}; same pesdb name, efHUB age {best_entry.get('age')})")
    b["card"] = best
    return b


def _relink_entry(row, card, old_id, entry, why):
    common = {"old_id": old_id, "new_id": card["id"], "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard"), "new_rating": round(float(entry["rating"]), 2)}
    common.update(positions_change(row, entry))
    pos = main_position(entry.get("prof"), card["pos"])
    if pos != row["position"]:
        common["new_pos"] = pos
    return _action("relink", row, **common, reason=why)


def relink_text(a):
    head = f"relinked {a['name']}"
    if a.get("new_pos"):
        head += f" {a['pos']} -> {a['new_pos']}"
    if str(a.get("old_id") or "") == str(a["new_id"]):
        how = f"card #{a['new_id']}, position changed in an update"
    elif a.get("old_id"):
        how = f"card #{a['old_id']} -> #{a['new_id']}"
    else:
        how = f"card #{a['new_id']}"
    return f"{head} ({how}), rating {a['rating']:.2f} -> {a['new_rating']:.2f}"


def _after_conflict(a, conflict, hit=None):
    if not conflict:
        return a
    if hit is not None:
        a["old_id"] = str(hit["id"])
    a["reason"] = f"{conflict}; {a['reason']}"
    return a


def _name_note(query, card):
    if cardfetch.name_score(query, card["name"]) or cardfetch.loose_score(query, card["name"]):
        return ""
    return f"; pesdb name '{card['name']}' does not match"


def _rate(row, card, card_id, why, query):
    new, entry, err = efhub_rating(card)
    common = {"old_id": card_id, "new_id": card_id, "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard")}
    if isinstance(err, efhub.DataOnly):
        return _action("remove", row, old_id=card_id, brief=f"card #{card_id} is data-only (not selectable)",
                       reason=f"{err}; {why}")
    if err:
        return _action("unresolved", row, **common, reason=f"{why}; efHUB rating failed: {err}")
    common.update(positions_change(row, entry))
    note = _name_note(query, card)
    pos = main_position(entry.get("prof"), card.get("pos"))
    if pos and pos != row["position"]:
        source = "" if pos == card.get("pos") else f"; efHUB lists it as {pos}, pesdb's cached list as {card['pos']}"
        return _action("relink", row, **common, new_rating=round(new, 2), new_pos=pos,
                       reason=f"card #{card_id} is now a Standard {pos} card (position changed in an "
                              f"update{source}); {why}{note}")
    if round(new, 2) != round(float(row["rating"]), 2):
        return _action("rating", row, **common, new_rating=round(new, 2), reason=f"efHUB rating; {why}{note}")
    return _action("ok", row, **common, new_rating=round(new, 2), reason=f"{why}{note}")


def _relink_or_link(row, card, old_id, where, club=None):
    new, entry, err = efhub_rating(card)
    where = f"{where}; {club}" if club else where
    common = {"old_id": old_id, "new_id": card["id"], "ovr": card["ovr"], "max": card.get("max", card["ovr"]),
              "type": card.get("type", "Standard")}
    if isinstance(err, efhub.DataOnly):
        return _action("remove", row, old_id=old_id, brief=f"only a data-only {row['position']} card "
                                                           f"(#{card['id']}, not selectable)",
                       reason=f"{where}; {err}")
    if err:
        return _action("unresolved", row, **common, reason=f"{where}; efHUB rating failed: {err}")
    common.update(positions_change(row, entry))
    common["new_rating"] = round(new, 2)
    pos = main_position(entry.get("prof"), card["pos"])
    if pos != row["position"]:
        common["new_pos"] = pos
    changed = round(new, 2) != round(float(row["rating"]), 2)
    if old_id:
        return _action("relink", row, **common,
                       reason=f"cached card #{old_id} is not a Standard {row['position']} card any more; "
                              f"same player found on {where}")
    kind = "rating" if changed else "link"
    why = f"no cached card id; linked via {where}"
    return _action(kind, row, **common, seed=True, reason=f"efHUB rating; {why}" if changed else why)


def format_positions_change(a):
    fmt = efhub.format_positions
    return (f"  {'standard':<10} positions {a['name']} ({a['pos']}): {fmt(a['old_prof'])} {fmt(a['old_semi'])} -> "
            f"{fmt(a['new_prof'])} {fmt(a['new_semi'])}")


def format_rename(a):
    r = a["rename"]
    return f"  {'standard':<10} renamed {a['name']} -> {r['to']} (Transfermarkt {r['tm_id']}, {r['club']})"


def format_action(a, verbose=False):
    lines = _format_action(a, verbose)
    if a.get("rename"):
        lines.insert(0, format_rename(a))
    if a.get("new_prof") is not None:
        lines.append(format_positions_change(a))
    return lines


def _format_action(a, verbose=False):
    head = f"{a['name']} ({a['pos']} {a['rating']:.2f})"
    kind = a["action"]
    if kind in ("link", "ok") and not verbose:
        return []
    detail = a["reason"]
    if kind == "rating":
        body = f"rating {a['name']} ({a['pos']}) {a['rating']:.2f} -> {a['new_rating']:.2f}"
        detail = f"#{a['new_id']} OVR {a['ovr']}; {a['reason']}"
    elif kind == "relink" and (a.get("new_pos") or str(a.get("old_id")) == str(a["new_id"])):
        body = relink_text(a)
        detail = f"OVR {a['ovr']}; {a['reason']}"
    elif kind == "relink":
        body = f"relink {head} #{a['old_id']} -> #{a['new_id']}, rating -> {a['new_rating']:.2f}"
        detail = f"OVR {a['ovr']}; {a['reason']}"
    elif kind == "remove":
        body = f"remove {head}: {a['brief']}"
    elif kind in ("link", "ok"):
        return [f"  {'standard':<10} {kind} {head} #{a['new_id']} OVR {a['ovr']}: {a['reason']}"]
    else:
        old = f" #{a['old_id']}" if a.get("old_id") else ""
        return [f"  {'standard':<10} ! unresolved {head}{old}: {a['reason']}"]
    lines = [f"  {'standard':<10} {body}"]
    if verbose:
        lines.append(f"  {'':<10}   {detail}")
    return lines


def prepare_renames(country, plan, out=print):
    for a in plan:
        r = a.get("rename")
        if not r:
            continue
        status, nums, note = standard_numbers.numbers_for_pid_sync(country, r["card"], r["tm_id"])
        set_player_name(r["tm_id"], r["to"])
        r["numbers"] = list(nums)
        shown = "/".join(nums) if nums else f"{status or 'not fetched'}: {note}"
        out(f"  {'standard':<10} numbers {r['to']} [{r['tm_id']}] {shown}")
