import csv
import math
import re

from common.files import read_bytes, write_atomic

COLUMNS = ("name", "position", "rating", "recent", "card", "proficient", "semiproficient")
RESERVE_COLUMNS = tuple(column for column in COLUMNS if column != "recent")
POSITION_ORDER = ("CF", "SS", "LWF", "RWF", "AMF", "LMF", "RMF", "CMF", "DMF", "CB", "LB", "RB", "LWB", "RWB", "GK")
POSITION_RANK = {position: i for i, position in enumerate(POSITION_ORDER)}
CARD_TYPES = {
    "standard": "Standard", "standrd": "Standard", "standad": "Standard", "highlight": "Highlight",
    "epic": "Epic", "showtime": "Showtime", "bigtime": "BigTime",
}
FLAGS = {"true": True, "yes": True, "1": True, "false": False, "no": False, "0": False, "": False}
BRACKETS = re.compile(r"\[([^\]]*)\]")


class FormatError(ValueError):
    pass


def position_list(text):
    return [part.upper() for part in re.split(r"[\s,;/]+", text.strip()) if part]


def _bracket_cells(line):
    lists = list(BRACKETS.finditer(line))
    if len(lists) != 2:
        raise FormatError("expected two bracketed position lists")
    cells = [cell.strip() for cell in line[:lists[0].start()].rstrip(" ,").split(",")]
    recent = next((cell for cell in cells[3:] if cell.lower() in ("true", "false")), "")
    cards = [cell for cell in cells[3:] if cell and cell != recent]
    if len(cells) < 4 or len(cards) != 1:
        raise FormatError("expected name, position, rating, card type and two position lists")
    return dict(zip(COLUMNS, [*cells[:3], recent, cards[0], lists[0][1], lists[1][1]]))


def _row(cells, line):
    name = " ".join((cells.get("name") or "").split())
    if not name:
        raise FormatError("player name is empty")
    position = (cells.get("position") or "").upper()
    if position not in POSITION_RANK:
        raise FormatError(f"invalid position '{cells.get('position') or ''}'")
    try:
        rating = float(cells.get("rating") or "")
    except ValueError:
        raise FormatError(f"invalid rating '{cells.get('rating') or ''}'") from None
    if not math.isfinite(rating) or rating < 0:
        raise FormatError("rating must be a finite non-negative value")
    recent = FLAGS.get((cells.get("recent") or "").lower())
    if recent is None:
        raise FormatError(f"recent must be true or false, not '{cells['recent']}'")
    card_type = CARD_TYPES.get((cells.get("card") or "").lower().replace(" ", ""))
    if card_type is None:
        raise FormatError(f"unknown card type '{cells.get('card') or ''}'")
    lists = {key: position_list(cells.get(key) or "") for key in ("proficient", "semiproficient")}
    wrong = [position for found in lists.values() for position in found if position not in POSITION_RANK]
    if wrong:
        raise FormatError(f"invalid position(s) {', '.join(wrong)}")
    return {"name": name, "position": position, "rating": rating, "recent": recent, "card_type": card_type,
            "proficient_positions": ",".join(lists["proficient"]),
            "semiproficient_positions": ",".join(lists["semiproficient"]), "line": line}


def _columns_of(cells, columns):
    fourth = cells[3].lower() if len(cells) > 3 else ""
    if tuple(columns) == COLUMNS and fourth.replace(" ", "") in CARD_TYPES:
        return RESERVE_COLUMNS
    if tuple(columns) == RESERVE_COLUMNS and fourth in ("true", "false"):
        return COLUMNS
    return columns


def scan(text):
    rows, errors, header = [], [], None
    for number, line in enumerate(text.lstrip("\ufeff").splitlines(), start=1):
        if not line.strip(" ,\t"):
            continue
        try:
            if "[" in line:
                rows.append(_row(_bracket_cells(line), number))
                continue
            cells = [cell.strip() for cell in next(csv.reader([line]))]
            if header is None and cells[0].lower() == "name":
                header = [cell.lower() for cell in cells]
                missing = [column for column in RESERVE_COLUMNS if column not in header]
                if missing:
                    raise FormatError(f"missing column(s) {', '.join(missing)}")
                continue
            columns = _columns_of(cells, header or COLUMNS)
            if len(cells) not in (len(columns), len(columns) - 1):
                raise FormatError(f"expected {len(columns)} columns ({', '.join(columns)}), found {len(cells)}")
            rows.append(_row(dict(zip(columns, cells)), number))
        except (FormatError, csv.Error) as exc:
            errors.append(f"line {number}: {exc}: {line.strip()}")
    return rows, errors


def parse(text, source="players file"):
    rows, errors = scan(text)
    if errors:
        raise FormatError("\n".join(f"{source} {error}" for error in errors))
    return rows


def read(path):
    data = read_bytes(path)
    if data is None:
        raise FileNotFoundError(f"Players file not found: {path}")
    return parse(data.decode("utf-8"), getattr(path, "name", str(path)))


def in_order(rows):
    return sorted(rows, key=lambda row: (row["card_type"] == "Standard", POSITION_RANK[row["position"]], -row["rating"]))


def _cells(row, columns):
    values = {"name": row["name"], "position": row["position"], "rating": f"{row['rating']:.2f}",
              "recent": "true" if row.get("recent") else "false", "card": row["card_type"],
              "proficient": " ".join(position_list(row["proficient_positions"])),
              "semiproficient": " ".join(position_list(row["semiproficient_positions"]))}
    return [values[column] for column in columns]


def _line(cells):
    if any("," in cell or '"' in cell for cell in cells):
        raise FormatError(f"commas and quotes are not allowed inside a column: {cells}")
    return ", ".join(cells).rstrip()


def dump(rows, columns=COLUMNS):
    return "".join(f"{line}\n" for line in (_line(columns), *(_line(_cells(row, columns)) for row in in_order(rows))))


def row_text(row):
    return _line(_cells(row, COLUMNS))


def write(path, rows, columns=COLUMNS):
    data = dump(rows, columns).encode("utf-8")
    if read_bytes(path) == data:
        return False
    write_atomic(path, data)
    return True
