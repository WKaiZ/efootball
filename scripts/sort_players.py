import glob
import os
import sys
import tempfile
from pathlib import Path
from stat import S_IMODE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, ROOT)
from scripts.fetch_game_data import parse_line as validate_row

POSITION_ORDER = [
    "CF", "SS", "LWF", "RWF", "AMF", "LMF", "RMF", "CMF", "DMF", "CB", "LB", "RB", "GK",
]
POSITION_RANK = {pos: i for i, pos in enumerate(POSITION_ORDER)}

CANONICAL_TYPES = {
    "standard": "Standard",
    "standrd": "Standard",
    "standad": "Standard",
    "highlight": "Highlight",
    "epic": "Epic",
    "showtime": "Showtime",
    "bigtime": "BigTime",
}


def canonical_type(raw_type):
    key = raw_type.strip().lower().replace(" ", "")
    return CANONICAL_TYPES.get(key, raw_type.strip())


def parse_line(line):
    parts = line.split(",", 5)
    if len(parts) < 6:
        return None
    name, position, rating, flag, raw_type, rest = parts
    try:
        rating_value = float(rating.strip())
    except ValueError:
        return None
    ctype = canonical_type(raw_type)
    normalized_line = f"{name.strip()}, {position.strip()}, {rating.strip()}, {flag.strip()}, {ctype}, {rest.strip()}"
    return (position.strip().upper(), rating_value, ctype, normalized_line)


def sort_key(player):
    position, rating, _ctype, _line = player
    return (POSITION_RANK.get(position, len(POSITION_ORDER)), -rating)


def sort_file(path):
    with open(path, "r", encoding="utf-8") as f:
        raw_lines = f.readlines()

    non_standard = []
    standard = []
    comments = []
    for line_number, line in enumerate(raw_lines, 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            comments.append(line.rstrip("\r\n"))
            continue
        if not stripped:
            continue
        valid, row = validate_row(stripped, line_number)
        parsed = parse_line(stripped)
        if not valid or parsed is None:
            detail = row.get("error") or f"Line {line_number}: malformed player row"
            raise ValueError(f"{path}: {detail}")
        if parsed[2] not in CANONICAL_TYPES.values():
            raise ValueError(f"{path}: line {line_number}: unknown card type {parsed[2]!r}")
        group = standard if parsed[2] == "Standard" else non_standard
        group.append((parsed, comments))
        comments = []

    if not non_standard and not standard:
        return 0, 0, []
    out_lines = []
    for group in (non_standard, standard):
        if group and out_lines:
            out_lines.append("")
        for player, notes in sorted(group, key=lambda item: sort_key(item[0])):
            out_lines.extend(notes)
            out_lines.append(player[3])
    out_lines.extend(comments)
    content = "\n".join(out_lines) + "\n"
    if content != "".join(raw_lines):
        with tempfile.NamedTemporaryFile("w", dir=Path(path).parent, delete=False, encoding="utf-8") as tmp:
            try:
                tmp.write(content)
                tmp.flush()
                os.chmod(tmp.name, S_IMODE(os.stat(path).st_mode))
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    return len(non_standard), len(standard), []


def main():
    repo_root = ROOT
    files = [os.path.abspath(path) for path in sys.argv[1:]]
    if not files:
        files = sorted(glob.glob(os.path.join(repo_root, "**", "*_players.txt"), recursive=True))
    if not files:
        print("No *_players.txt files found.")
        return
    for path in files:
        try:
            ns, st, _ = sort_file(path)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"{os.path.relpath(path, repo_root)}: {ns} non-standard + {st} standard")


if __name__ == "__main__":
    main()
