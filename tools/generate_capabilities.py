"""Generate planned endpoints and frontend capability metadata from one manifest.

Source: ``contracts/capabilities.json`` (P2-11).
Outputs:
  - ``contracts/planned_endpoints.json``
  - ``web/src/lib/capabilities.gen.ts``

Usage:
    python tools/generate_capabilities.py          # write both outputs
    python tools/generate_capabilities.py --check  # fail if outputs are stale
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from contracts import capabilities  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="generate_capabilities")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    doc = capabilities.load()
    errors = capabilities.validate_manifest(doc)
    if errors:
        for error in errors:
            print(f"error: {error}")
        return 1
    if args.check:
        stale = capabilities.check_outputs(doc)
        if stale:
            for error in stale:
                print(f"stale: {error}")
            return 1
        print("capabilities outputs are in sync")
        return 0
    for path in capabilities.write_outputs(doc):
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
