from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = str(ROOT / "pes.db")
CARD_CACHE_PATH = ROOT / "data" / "card_cache.json"
CARD_NAMES_PATH = ROOT / "data" / "card_names.json"
