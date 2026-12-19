import asyncio
import os
import shutil
import sys
from collections import Counter
from types import SimpleNamespace

from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from common import playerfile
from common.nations import players_path, slug
from common.report import announce
from jersey_fetch.constants import DEBUG_HTML_DIR
from jersey_fetch.discovery import get_transfermarkt_id
from jersey_fetch.espn import espn_seed_entry
from jersey_fetch.lineup import alt_names, evidence, file_flags, file_pids, latest_lineup, match_recent, report
from jersey_fetch.names import (
    invalid_transfermarkt_title,
    nation_country_names_for_filter,
    nation_labels_equivalent,
    normalize_name,
)
from jersey_fetch.players_file import (
    build_player_profiles,
    build_player_search_hints,
    country_display_name,
    parse_args,
    position_search_phrase,
    rewrite_rows,
)
from jersey_fetch.storage import (
    get_manual_override,
    get_official_name,
    init_db,
    load_cached_numbers_from_db,
    load_game_data_player_map,
    load_jersey_entries_for_player,
    load_player_id_map,
    merge_jersey_entries,
    seed_jersey,
    shared_player_id_for_name,
    store_jersey_entries,
    strip_seeded_head_entries,
    warn_cached_jersey_nation_mismatch,
    warn_jersey_entries_nation_mismatch,
)
from jersey_fetch.transfermarkt import (
    PROFILE_FALLBACK_SEASON,
    Blocked,
    extract_national_numbers_from_html,
    extract_senior_profile_shirt_number,
    fetch_transfermarkt_rueckennummern_html,
    html_looks_like_waf_challenge,
    launch_chromium,
    maybe_note_transfermarkt_waf_once,
    shirt_history_grid_present,
)

async def _profile_shirt_fallback(player_id, expected_nation_label):
    if not expected_nation_label:
        return None
    print(f"  No senior shirt history; checking national team career for {player_id}")
    await asyncio.sleep(5)
    number = await asyncio.to_thread(
        extract_senior_profile_shirt_number, player_id, expected_nation_label
    )
    if number is None:
        print("  National team career has no senior shirt number.")
        return None
    print(
        f"  Using profile #{number} as {PROFILE_FALLBACK_SEASON} {expected_nation_label}."
    )
    return {
        "season": PROFILE_FALLBACK_SEASON,
        "country": expected_nation_label,
        "number": str(number),
    }


def name_taken_by_other(conn, name, player_id):
    key = normalize_name(name)
    return any(
        normalize_name(other) == key and str(pid) != str(player_id)
        for pid, other in conn.execute("SELECT player_id, name FROM players")
    )


async def fetch_numbers_for_player(
    playwright,
    name,
    player_id,
    conn,
    db_name_override=None,
    cache_country_filter=None,
    espn_seed_entry=None,
    expected_nation_label=None,
    use_cache=True,
):
    nums = load_cached_numbers_from_db(
        conn, player_id, country_filter=cache_country_filter
    ) if use_cache else []
    if nums:
        warn_cached_jersey_nation_mismatch(conn, player_id, expected_nation_label)
        return (nums, True)
    url = f"https://www.transfermarkt.com/-/rueckennummern/spieler/{player_id}"
    try:
        html = await fetch_transfermarkt_rueckennummern_html(playwright, url)
    except PlaywrightError as exc:
        print(f"  Could not load {url} ({str(exc).splitlines()[0]}). Skipping for now.")
        if espn_seed_entry:
            official_name = db_name_override or name
            warn_jersey_entries_nation_mismatch(
                [espn_seed_entry], expected_nation_label, official_name, player_id
            )
            nums, by_number = store_jersey_entries(
                conn, player_id, official_name, [espn_seed_entry], cache_country_filter=cache_country_filter
            )
            print(f"  {'numbers':<10} {official_name} [{player_id}] (ESPN fallback)  {_format_numbers(nums, by_number)}")
            return (nums, False)
        return ([], False)
    maybe_note_transfermarkt_waf_once(html)
    soup = BeautifulSoup(html, "html.parser")
    official_name = name
    title_tag = soup.find("title")
    if title_tag and title_tag.string:
        title_text = title_tag.string.strip()
        parts = title_text.split(" - ", 1)
        if parts:
            candidate_name = parts[0].strip()
            if not invalid_transfermarkt_title(candidate_name):
                official_name = candidate_name
    if db_name_override:
        official_name = db_name_override
    elif name_taken_by_other(conn, official_name, player_id):
        existing = get_official_name(conn, player_id)
        official_name = existing if existing and not name_taken_by_other(conn, existing, player_id) else name
    _, senior_entries = extract_national_numbers_from_html(html)
    has_expected_nation_entry = (
        any(
            nation_labels_equivalent(entry.get("country"), expected_nation_label)
            for entry in senior_entries
        )
        if expected_nation_label
        else bool(senior_entries)
    )
    if shirt_history_grid_present(html) and not has_expected_nation_entry:
        profile_entry = await _profile_shirt_fallback(player_id, expected_nation_label)
        if profile_entry:
            senior_entries = merge_jersey_entries(profile_entry, senior_entries)
    if not senior_entries and os.environ.get("EFOOTBALL_DEBUG_HTML", "").lower() in {"1", "true", "yes"}:
        os.makedirs(DEBUG_HTML_DIR, exist_ok=True)
        debug_path = os.path.join(DEBUG_HTML_DIR, f"debug_playwright_{player_id}.html")
        try:
            with open(debug_path, "w", encoding="utf-8") as f:
                f.write(html)
            print(f"  Wrote debug HTML to {debug_path}")
        except Exception as e:
            print(f"  Failed to write debug HTML for {player_id}: {e}")
    entries = senior_entries
    entries = merge_jersey_entries(espn_seed_entry, entries)
    warn_jersey_entries_nation_mismatch(entries, expected_nation_label, official_name, player_id)
    nums, by_number = store_jersey_entries(
        conn, player_id, official_name, entries, cache_country_filter=cache_country_filter
    )
    if by_number:
        print(f"  {'numbers':<10} {official_name} [{player_id}]  {_format_numbers(nums, by_number)}")
    else:
        print(f"  {'numbers':<10} {name} [{player_id}]  {'BLOCKED by human verification; retry with TRANSFERMARKT_INTERACTIVE=1' if html_looks_like_waf_challenge(html) else 'NONE FOUND'}")
    return (nums, False)

def _format_numbers(nums, by_number):
    return " · ".join(f"#{n} {', '.join(sorted(by_number[n]))}" for n in nums)


def seed_recent_numbers_into_db(
    conn, country_name, country_label, player_rows, recent_numbers, reset_seeded=False,
    recent_flags=None, row_ids=None, skip_unfetched=False,
):
    recent_flags = recent_flags or {}
    row_ids = row_ids or {}
    if not recent_numbers and not (reset_seeded and recent_flags):
        return
    id_map = load_player_id_map(conn)
    game_data_map = load_game_data_player_map(conn, country_name)
    ambiguous_names = {
        name for name, count in Counter(normalize_name(row["name"]) for row in player_rows).items() if count > 1
    }
    updated = 0
    for row in player_rows:
        name = row["name"]
        player_position = row["position"]
        key = normalize_name(name)
        seed_entry = recent_numbers.get(key)
        is_recent = recent_flags.get(key)
        remove_stale_seed = reset_seeded and is_recent is False
        if not seed_entry and not remove_stale_seed:
            continue
        override = get_manual_override(country_name, name, position=player_position)
        pid_str = override["player_id"] if override else None
        if not pid_str:
            pid_str = row_ids.get((key, player_position.strip().upper()))
        if not pid_str and (key, player_position.strip().upper()) in row_ids:
            continue
        if not pid_str:
            pid_str = game_data_map.get((key, player_position.strip().upper()))
        if not pid_str and key not in ambiguous_names:
            pid_str = id_map.get(key)
        if not pid_str and key in ambiguous_names:
            pid_str = shared_player_id_for_name(game_data_map, player_rows, key)
        if not pid_str:
            print(f"  {'seed':<10} skipped {name} ({player_position}): no cached Transfermarkt ID (--refetch fetches new players)")
            continue
        existing = load_jersey_entries_for_player(conn, pid_str)
        if skip_unfetched and not existing:
            continue
        base = (
            strip_seeded_head_entries(existing, country_label)
            if reset_seeded and (seed_entry or remove_stale_seed)
            else existing
        )
        if remove_stale_seed:
            if len(base) == len(existing):
                continue
            official = get_official_name(conn, pid_str) or name
            store_jersey_entries(conn, pid_str, official, base)
            print(f"  {'seed':<10} {official}: removed {len(existing) - len(base)} stale ESPN seed row(s)")
            updated += 1
            continue
        merged = merge_jersey_entries(seed_entry, base)
        as_key = lambda rows: [
            ((e.get("season") or "").strip(), e.get("country"), int(e["number"])) for e in rows
        ]
        if as_key(merged) == as_key(existing):
            continue
        official = get_official_name(conn, pid_str) or name
        store_jersey_entries(conn, pid_str, official, merged)
        reset_note = f" (reset {len(existing) - len(base)} stale)" if reset_seeded and len(base) != len(existing) else ""
        print(f"  {'seed':<10} {official} #{seed_entry['number']}{reset_note}")
        updated += 1


def _standard_modules():
    scripts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import cardfetch
    import efhub
    import reserve
    import standard_numbers
    from standard import cards, data, espn, matching, write
    return SimpleNamespace(cardfetch=cardfetch, efhub=efhub, reserve=reserve, standard_numbers=standard_numbers,
                           cards=cards, data=data, espn=espn, matching=matching, write=write)


def _espn_label(info):
    jersey = f"#{info['jersey']}" if info.get("jersey") is not None else "no #"
    return f"{info['espn']} ({info.get('role') or '?'}, {jersey})"


async def add_espn_standard_players(
    conn, country_name, country_label, rows, unmatched, latest_match,
    recent_flags, recent_numbers, preset_row_ids, scrape_ids,
):
    modules = _standard_modules()
    cardfetch, efhub, standard_numbers = modules.cardfetch, modules.efhub, modules.standard_numbers
    cards, data, espn, matching = modules.cards, modules.data, modules.espn, modules.matching
    cardfetch.PROGRESS = cards.show_fetch
    efhub.PROGRESS = cards.show_fetch
    print(f"  {'espn':<10} {len(unmatched)} ESPN squad player(s) match no row; looking for Standard cards")
    existing_names = [row["name"] for row in rows]
    plans = []
    try:
        nation_cards = cardfetch.standard_cards(country_name)[0]
        for espn_player in unmatched:
            info = espn.espn_lookup(country_name, espn_player, existing_names, nation_cards)
            plans.append(info)
            if info["outcome"] != "add":
                print(f"  {'espn':<10} - {_espn_label(info)}: skipped, {info['outcome']}: {info['reason']}")
    except (cardfetch.Unavailable, efhub.EfhubError) as exc:
        print(f"  {'espn':<10} ! pesdb/efHUB lookup stopped ({type(exc).__name__}: {exc}); "
              f"remaining ESPN players not checked")
    added = []
    async with async_playwright() as p:
        session = standard_numbers.Session(p, conn)
        try:
            for info in plans:
                if info["outcome"] != "add":
                    continue
                card = info["card"]
                if any(a["card_id"] == card["id"] for a in added):
                    print(f"  {'espn':<10} - {_espn_label(info)}: skipped, card #{card['id']} already added")
                    continue
                try:
                    pid, how = await standard_numbers.tm_id_for_card(
                        session, country_name, card, extra_names=info["names"]
                    )
                except standard_numbers.Blocked as exc:
                    print(f"  {'espn':<10} ! Transfermarkt stopped ({exc}); remaining ESPN players not added")
                    break
                head = (f"{_espn_label(info)}: Standard card #{card['id']} '{card['name']}' {card['pos']} "
                        f"OVR {card['ovr']} ({info['where']}, {info['how']}), efHUB {info['rating']:.2f}")
                if not pid:
                    print(f"  {'espn':<10} - {head}; skipped, {how}")
                    continue
                row_name = card["name"]
                taken = [n for n in [matching.name_owner(country_name, row_name, card["pos"])]
                         if n and str(n) != str(pid)]
                if taken or any(normalize_name(n) == normalize_name(row_name) for n in existing_names):
                    new, notes = matching.pick_new_name(
                        country_name, pid, card, card["pos"], [row_name])
                    if not new:
                        print(f"  {'espn':<10} ! {head}; unresolved, name '{row_name}' maps to another player "
                              f"({'; '.join(notes)})")
                        continue
                    print(f"  {'espn':<10}   name '{row_name}' maps to another player; using '{new}' "
                          f"(Transfermarkt {pid})")
                    row_name = new
                    data.set_player_name(pid, new)
                tm_rows = standard_numbers.tm_numbers(conn, pid, country_label)
                item = {"name": row_name, "tm_name": row_name, "card_name": card["name"], "pos": card["pos"],
                        "rating": info["rating"], "prof": info["prof"], "semi": info["semi"],
                        "card_id": card["id"], "type": "Standard", "ovr": card["ovr"],
                        "max": card.get("max", card["ovr"]), "tm_id": str(pid), "jersey": info.get("jersey"),
                        "recent": True}
                added.append(item)
                numbers_note = (f"Transfermarkt numbers in pes.db {tm_rows}" if tm_rows
                                else "no Transfermarkt rows in pes.db; loop scrapes")
                print(f"  {'espn':<10} + {head}; Transfermarkt {pid} via {how}; {numbers_note}")
                print(f"  {'espn':<10}   row: {modules.write.row_text(item)}")
                if not tm_rows:
                    scrape_ids.add(str(pid))
        finally:
            await session.close()
    if not added:
        return rows, added
    rows = save_new_rows(country_name, rows, added, latest_match, recent_flags, recent_numbers, preset_row_ids)
    print(f"  {'espn':<10} {len(added)} Standard row(s) added to {players_path(country_name).name}")
    return rows, added


def save_new_rows(country_name, rows, added, latest_match, recent_flags, recent_numbers, preset_row_ids):
    for item in added:
        key = normalize_name(item["name"])
        preset_row_ids[(key, item["pos"])] = item["tm_id"]
        recent_flags[key] = True
        if item.get("jersey") is not None and latest_match:
            recent_numbers[key] = espn_seed_entry(latest_match, item["jersey"])
    new_row = _standard_modules().write.new_row
    playerfile.write(players_path(country_name), rows + [new_row(item) for item in added])
    return playerfile.read(players_path(country_name))


async def call_up_reserves(
    conn, country_name, rows, latest_match, recent_flags, recent_numbers, preset_row_ids, scrape_ids,
):
    modules = _standard_modules()
    modules.cardfetch.PROGRESS = modules.efhub.PROGRESS = modules.cards.show_fetch
    reserve = modules.reserve
    try:
        reserve_rows = reserve.load()
    except playerfile.FormatError as exc:
        print(f"  {'reserve':<10} ! nobody called up, the reserve list has lines that cannot be read:\n{exc}")
        announce("Nobody called up: fix these lines in the reserve list", str(exc).splitlines())
        return rows, [], []
    pairs = reserve.candidates(reserve_rows, latest_match)
    if not pairs:
        return rows, [], []
    row_ids = load_game_data_player_map(conn, country_name)
    async with async_playwright() as p:
        session = modules.standard_numbers.Session(p, conn)
        try:
            found = await reserve.call_up(session, country_name, rows, row_ids, reserve_rows, pairs, latest_match["event_id"])
        finally:
            await session.close()
    items = found["items"]
    if items:
        reserve.remember_names(items)
        kept = [{**row, "recent": row["recent"] or row["name"] in {item["name"] for item in items}}
                for row in rows if row["line"] not in found["replaced"]]
        rows = save_new_rows(country_name, kept, items, latest_match, recent_flags, recent_numbers, preset_row_ids)
        scrape_ids |= {item["tm_id"] for item in items if not load_jersey_entries_for_player(conn, item["tm_id"])}
    if items or found["dropped"]:
        reserve.take_out([item["row"] for item in items] + [row for row, _why in found["dropped"]])
    announce("Called up from the reserve list",
             [f"{item['name']} ({item['pos']} {item['rating']:.2f})" for item in items])
    announce("Reserve cards removed", [f"{reserve.card_label(row)}: {why}" for row, why in found["dropped"]])
    return rows, items, found["players"]


def seed_espn_card_caches(country_name, added, name_changes):
    espn = _standard_modules().espn
    items = [{**item, "tm_name": name_changes.get(normalize_name(item["name"]), item["name"])} for item in added]
    espn.seed_espn_caches(country_name, items)


async def main():
    country, force_refetch, game_id, game_index, lineup_only, rescrape = parse_args(sys.argv)
    country_name = slug(country)
    players_file = players_path(country_name)
    try:
        rows = playerfile.read(players_file)
    except (OSError, playerfile.FormatError) as exc:
        raise SystemExit(str(exc)) from exc
    country_label = country_display_name(country_name)
    player_profiles = build_player_profiles(rows)
    recent_flags = {}
    recent_numbers = {}
    unmatched = []
    latest_match = latest_lineup(
        country_name, refresh=lineup_only or force_refetch, game_id=game_id, game_index=game_index
    )
    if latest_match:
        keys = list(player_profiles)
        keyed_pids = file_pids(country_name)
        result = match_recent(player_profiles, latest_match, alt_names(country_name, keys, keyed_pids),
                              evidence(country_name, keyed_pids))
        recent_flags, recent_numbers, unmatched = result["flags"], result["numbers"], result["unmatched"]
        report(player_profiles, file_flags(rows), result)
        if recent_flags:
            rows, changed = rewrite_rows(rows, recent_flags=recent_flags)
            if changed:
                playerfile.write(players_file, rows)
                rows = playerfile.read(players_file)
                print(f"  {'recent':<10} RECENT column updated in {players_file.name}")
    if lineup_only:
        print(f"  {'fetch':<10} Transfermarkt skipped (--lineup-only)")
        conn = init_db()
        try:
            seed_recent_numbers_into_db(
                conn, country_name, country_label, rows, recent_numbers,
                reset_seeded=True, skip_unfetched=True,
            )
        finally:
            conn.close()
        return
    conn = init_db()
    preset_row_ids = {}
    scrape_ids = set()
    called_up, espn_added = [], []
    if latest_match:
        rows, called_up, arrived = await call_up_reserves(
            conn, country_name, rows, latest_match, recent_flags, recent_numbers, preset_row_ids, scrape_ids,
        )
        unmatched = [player for player in unmatched if player not in arrived]
    if unmatched and force_refetch:
        rows, espn_added = await add_espn_standard_players(
            conn, country_name, country_label, rows, unmatched, latest_match,
            recent_flags, recent_numbers, preset_row_ids, scrape_ids,
        )
    player_search_hints = build_player_search_hints(rows)
    if force_refetch and not rescrape:
        seed_recent_numbers_into_db(
            conn, country_name, country_label, rows, recent_numbers,
            reset_seeded=True, recent_flags=recent_flags,
            row_ids={k: (None if v in scrape_ids else v) for k, v in preset_row_ids.items()},
        )
    async with async_playwright() as p:
        id_map = load_player_id_map(conn)
        game_data_map = load_game_data_player_map(conn, country_name)
        had_error = False
        name_changes = {}
        refreshed_player_ids = set()
        fetched_player_ids = set()
        scraped_count = 0
        resolved_row_ids = dict(preset_row_ids)
        browser = page = None
        ambiguous_names = {
            name for name, count in Counter(normalize_name(row["name"]) for row in rows).items() if count > 1
        }
        for row in rows:
            name = row["name"]
            player_position = row["position"]
            norm_name = normalize_name(name)
            row_key = (norm_name, player_position.strip().upper())
            override = get_manual_override(country_name, name, position=player_position)
            pid_str = override["player_id"] if override else None
            if not pid_str:
                pid_str = resolved_row_ids.get(row_key)
            if not pid_str:
                pid_str = game_data_map.get(row_key)
            if not pid_str and norm_name not in ambiguous_names:
                pid_str = id_map.get(norm_name)
            if not pid_str and norm_name in ambiguous_names:
                pid_str = shared_player_id_for_name(game_data_map, rows, norm_name)
            if not pid_str:
                position_hint = position_search_phrase(player_position) or player_search_hints.get(norm_name)
                if page is None:
                    browser = await launch_chromium(p)
                    page = await browser.new_page()
                try:
                    pid_str = await get_transfermarkt_id(
                        name,
                        page,
                        country_label=country_label,
                        position_hint=position_hint,
                        playwright=p,
                    )
                except Blocked as exc:
                    print(f"  {'fetch':<10} ! Transfermarkt stopped ({exc}); remaining players not fetched")
                    had_error = True
                    break
                await asyncio.sleep(5)
            if not pid_str:
                print(f"  {'fetch':<10} ! could not resolve Transfermarkt ID for {name} ({player_position})")
                had_error = True
                continue
            resolved_row_ids[row_key] = str(pid_str)
            if norm_name not in ambiguous_names:
                id_map[norm_name] = str(pid_str)
            pid = int(pid_str)
            if pid in fetched_player_ids and not rescrape:
                load_cached_numbers_from_db(conn, pid)
                official = get_official_name(conn, pid)
                if not override and official and (official.strip() != name.strip()):
                    name_changes[norm_name] = official
                continue
            should_clear_country_cache = rescrape and pid not in refreshed_player_ids
            if should_clear_country_cache:
                cur = conn.cursor()
                country_names = nation_country_names_for_filter(country_label)
                placeholders = ", ".join("?" * len(country_names))
                cur.execute(
                    f"""
                    DELETE FROM jersey
                    WHERE player_id = ? AND country IN ({placeholders})
                    """,
                    [str(pid), *country_names],
                )
                conn.commit()
            db_name_override = name if override and override.get("preserve_name") else None
            cache_country_filter = country_label if rescrape else None
            espn_seed_entry = recent_numbers.get(normalize_name(name)) if force_refetch else None
            nums, used_cache = await fetch_numbers_for_player(
                p,
                name,
                pid,
                conn,
                db_name_override=db_name_override,
                cache_country_filter=cache_country_filter,
                espn_seed_entry=espn_seed_entry,
                expected_nation_label=country_label,
                use_cache=str(pid) not in scrape_ids,
            )
            if not nums:
                had_error = True
            fetched_player_ids.add(pid)
            refreshed_player_ids.add(pid)
            official = get_official_name(conn, pid)
            if not override and official and (official.strip() != name.strip()):
                name_changes[normalize_name(name)] = official
            if not used_cache:
                scraped_count += 1
                await asyncio.sleep(5)
        if browser is not None:
            await browser.close()
        print(f"  {'fetch':<10} {len(fetched_player_ids)} players · {scraped_count} scraped")
        for item in called_up:
            seed = recent_numbers.get(normalize_name(item["name"]))
            if seed and seed_jersey(conn, item["tm_id"], seed, country_label, item["name"]):
                print(f"  {'seed':<10} {item['name']} #{item['jersey']}")
        if not force_refetch:
            seed_recent_numbers_into_db(
                conn, country_name, country_label, rows, recent_numbers,
                reset_seeded=True, row_ids=resolved_row_ids, skip_unfetched=True,
            )
        if name_changes:
            rows, changed = rewrite_rows(rows, name_changes=name_changes)
            if changed:
                playerfile.write(players_file, rows)
                print(f"  {'fetch':<10} names updated to match Transfermarkt")
        if called_up or espn_added:
            seed_espn_card_caches(country_name, called_up + espn_added, name_changes)
        if not had_error and os.path.isdir(DEBUG_HTML_DIR):
            try:
                shutil.rmtree(DEBUG_HTML_DIR)
            except Exception:
                pass
