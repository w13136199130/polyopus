"""Check docs/31 manifest ↔ migrations ↔ source SQL table references (D-01).

Usage:
    python tools/reconcile_schema.py --check
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from contracts.schema_reconciliation import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
