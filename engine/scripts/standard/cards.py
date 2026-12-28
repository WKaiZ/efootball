from datetime import date

import cachedb
import cardfetch
import efhub
import standard_numbers


_GONE = set()


def _gone_note(card, why):
    if str(card["id"]) in _GONE:
        return
    _GONE.add(str(card["id"]))
    print(f"  {'lists':<10} cached card #{card['id']} '{card['name']}' no longer on the Standard list ({why}): "
          f"skipped", flush=True)


def current_cards(country, cards, pos=None):
    out = []
    for c in cards:
        status, cur, why = cardfetch.list_status(country, c["id"])
        if status in ("unavailable", "missing"):
            _gone_note(c, why)
            continue
        if cur:
            c = {**c, "pos": cur["pos"], "ovr": cur["ovr"], "max": cur.get("max", cur["ovr"])}
        if pos and c["pos"] != pos:
            continue
        out.append(c)
    return out


def current_iter(country, cards, positions):
    seen = set()
    for c in cards:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        for cur in current_cards(country, [c]):
            if cur["pos"] in positions and cur.get("type", "Standard") == "Standard":
                yield cur


def efhub_rating(card):
    try:
        entry = efhub_entry(card)
    except efhub.Blocked:
        raise
    except efhub.EfhubError as exc:
        return None, None, exc
    return float(entry["rating"]), entry, None


def split_csv(text):
    return [p for p in text.split(",") if p]


def cached_efhub(card):
    e = efhub.load_cache().get(str(int(card["id"])))
    if not e or efhub._entry_due(e, card["ovr"], date.today(), card.get("pos")) or not efhub.has_positions(e):
        return None
    return e


def main_position(prof, fallback):
    return prof[0] if isinstance(prof, list) and prof and prof[0] in cardfetch.POSITIONS else fallback


def positions_change(row, entry):
    if not efhub.has_positions(entry):
        return {}
    prof, semi = split_csv(row["proficient_positions"]), split_csv(row["semiproficient_positions"])
    if set(prof) == set(entry["prof"]) and set(semi) == set(entry["semi"]):
        return {}
    return {"old_prof": prof, "old_semi": semi, "new_prof": list(entry["prof"]), "new_semi": list(entry["semi"])}


def show_fetch(site, text):
    print(f"  {site:<10} {text}", flush=True)


def data_only_text(card):
    return (f"data-only card #{card['id']} '{card['name']}': no club, no GP price, level cap 1 (a licence-free "
            f"name; the game does not offer it for selection)")


def efhub_entry(card):
    before = len(efhub.REQUEST_LOG)
    entry = efhub.cached_entry(card["id"], ovr=card["ovr"], need_positions=True, pos=card.get("pos"),
                               need_status=True)
    if len(efhub.REQUEST_LOG) > before:
        show_fetch("efhub", f"{card['name']} ({card['pos']}) #{card['id']} {float(entry['rating']):.2f}")
    if efhub.data_only(entry):
        if standard_numbers.load_entry(card["id"]):
            cachedb.standard_tm_delete([str(card["id"])])
        raise efhub.DataOnly(data_only_text(card))
    return entry


def cached_data_only(card):
    return efhub.data_only(efhub.load_cache().get(str(int(card["id"]))))


def outfield_gk_familiarity(conn):
    for entry in efhub.load_cache().values():
        prof, semi = entry.get("prof"), entry.get("semi")
        if not efhub.has_positions(entry):
            continue
        main = prof[0] if prof else entry.get("pesdb_pos")
        if main != "GK" and ("GK" in prof or "GK" in semi):
            return True
    row = conn.execute(
        "SELECT 1 FROM game_data WHERE position != 'GK' AND (',' || proficient_positions || ',' LIKE '%,GK,%' "
        "OR ',' || semiproficient_positions || ',' LIKE '%,GK,%') LIMIT 1").fetchone()
    return row is not None
