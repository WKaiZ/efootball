import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
os.environ["EFOOTBALL_CACHE_DIR"] = tempfile.mkdtemp(prefix="efootball-test-cache-")
