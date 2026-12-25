import difflib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
PLAYERS_DIR = REPO / "players"
SQUADS_DIR = REPO / "squads"
RANKING_PATH = ROOT / "data" / "ranking.json"
RESERVE = "_reserve"
RESERVE_PATH = PLAYERS_DIR / f"{RESERVE}.csv"
GROUPS = ("contender", "challenger", "backup", "reserve")
GROUP_WORDS = {"contenders": "contender", "challengers": "challenger", **{group: group for group in GROUPS}}


def load_ranking():
    return json.loads(RANKING_PATH.read_text(encoding="utf-8"))


def groups():
    return {item["id"]: item["group"] for item in load_ranking()["countries"]}


def slug(country):
    name = Path(str(country).strip()).name
    return name[:-4] if name.endswith((".csv", ".txt")) else name


def group_of(country):
    found = groups().get(slug(country))
    if found is None:
        raise ValueError(f"unknown nation '{slug(country)}': not in {RANKING_PATH.relative_to(REPO)}")
    return found


def players_path(country):
    return PLAYERS_DIR / f"{slug(country)}.csv"


def squad_path(country):
    return SQUADS_DIR / f"{slug(country)}.txt"


def select(names):
    by_group = groups()
    picked = []
    for name in names or GROUPS:
        if name in GROUP_WORDS:
            group = GROUP_WORDS[name]
            picked += sorted(nation for nation, its_group in by_group.items() if its_group == group)
        elif slug(name) in by_group:
            picked.append(slug(name))
        else:
            near = difflib.get_close_matches(slug(name), by_group, n=3)
            hint = f" Did you mean {', '.join(near)}?" if near else ""
            raise ValueError(f"no nation or group named '{name}'.{hint}")
    return list(dict.fromkeys(nation for nation in picked if players_path(nation).is_file()))


if __name__ == "__main__":
    try:
        print("\n".join(f"{nation} {group_of(nation)}" for nation in select(sys.argv[1:])))
    except ValueError as exc:
        sys.exit(f"Error: {exc}")
