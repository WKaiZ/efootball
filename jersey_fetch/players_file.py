from jersey_fetch.constants import COUNTRY_DISPLAY_NAMES, POSITION_SEARCH_PHRASES
from jersey_fetch.names import normalize_name

def country_display_name(country_name):
    key = normalize_name(country_name)
    if key in COUNTRY_DISPLAY_NAMES:
        return COUNTRY_DISPLAY_NAMES[key]
    return country_name.replace("_", " ").replace("-", " ").strip().title()

def parse_args(argv):
    country_folder = "belgium"
    force_refetch = False
    game_id = None
    game_index = 1
    lineup_only = False
    rescrape = False
    positional = []
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in ("--refetch", "--refresh", "--no-cache"):
            force_refetch = True
        elif arg in ("--lineup-only", "--espn-lineup"):
            lineup_only = True
        elif arg == "--rescrape":
            rescrape = True
            force_refetch = True
        elif arg == "--gameid":
            if i + 1 < len(argv):
                game_id = argv[i + 1]
                i += 1
            else:
                raise SystemExit(
                    "Usage: python scripts/fetch_number.py [--refetch | --rescrape | --lineup-only] [--gameid <id>] [--game-index <N>] [country_folder]"
                )
        elif arg == "--game-index":
            if i + 1 < len(argv):
                try:
                    game_index = int(argv[i + 1])
                    if game_index < 1:
                        raise ValueError
                except ValueError:
                    raise SystemExit("--game-index must be a positive integer (1 = latest, 2 = second latest, ...)")
                i += 1
            else:
                raise SystemExit(
                    "Usage: python scripts/fetch_number.py [--refetch | --rescrape | --lineup-only] [--gameid <id>] [--game-index <N>] [country_folder]"
                )
        else:
            positional.append(arg)
        i += 1
    if len(positional) > 1:
        raise SystemExit(
            "Usage: python scripts/fetch_number.py [--refetch | --rescrape | --lineup-only] [--gameid <id>] [--game-index <N>] [country_folder]"
        )
    if positional:
        country_folder = positional[0]
    if lineup_only and force_refetch:
        raise SystemExit(
            "Cannot combine --lineup-only with --refetch/--rescrape. "
            "Use --lineup-only to refresh ESPN recent flags and seed numbers for players already cached. "
            "Use --refetch to also fetch Transfermarkt for players that have no cached numbers yet. "
            "Use --rescrape only to force a Transfermarkt re-scrape of every player."
        )
    if game_id and game_index != 1:
        raise SystemExit("Cannot combine --gameid with --game-index. Use one or the other.")
    return (country_folder, force_refetch, game_id, game_index, lineup_only, rescrape)

def rewrite_rows(rows, name_changes=None, recent_flags=None):
    name_changes, recent_flags = name_changes or {}, recent_flags or {}
    out = []
    for row in rows:
        key = normalize_name(row["name"])
        out.append({**row, "name": name_changes.get(key, row["name"]),
                    "recent": bool(recent_flags.get(key, row["recent"]))})
    return out, out != rows

def local_position_role(position):
    pos = (position or "").strip().upper()
    if pos == "GK":
        return "G"
    if pos in {"CB", "LB", "RB"}:
        return "D"
    if pos in {"DMF", "CMF", "AMF", "LMF", "RMF"}:
        return "M"
    if pos in {"LWF", "RWF", "SS", "CF"}:
        return "F"
    return None

def position_search_phrase(position):
    if not position:
        return ""
    return POSITION_SEARCH_PHRASES.get(position.strip().upper(), "")

def row_positions(row):
    return [row["position"], *row["proficient_positions"].split(","), *row["semiproficient_positions"].split(",")]

def build_player_profiles(rows):
    profiles = {}
    for row in rows:
        profile = profiles.setdefault(normalize_name(row["name"]), {"name": row["name"], "roles": set()})
        profile["roles"] |= {role for role in map(local_position_role, row_positions(row)) if role}
    return profiles

def build_player_search_hints(rows):
    hints = {}
    for row in rows:
        phrase = position_search_phrase(row["position"])
        if phrase:
            hints[normalize_name(row["name"])] = phrase
    return hints
