import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from common import nations, playerfile


def tidy(path):
    path = Path(path).resolve()
    columns = playerfile.RESERVE_COLUMNS if path == nations.RESERVE_PATH else playerfile.COLUMNS
    rows = playerfile.read(path)
    playerfile.write(path, rows, columns)
    standard = sum(row["card_type"] == "Standard" for row in rows)
    return len(rows) - standard, standard


def main():
    for path in [Path(arg) for arg in sys.argv[1:]] or sorted(nations.PLAYERS_DIR.glob("*.csv")):
        try:
            special, standard = tidy(path)
        except (OSError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc
        print(f"{path.name}: {special} special + {standard} standard")


if __name__ == "__main__":
    main()
