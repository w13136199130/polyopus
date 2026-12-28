"""Migrate local file categories to the default S3 backend and back.

Examples:
    python tools/storage_migrate.py --direction local-to-s3 --dry-run
    python tools/storage_migrate.py --direction local-to-s3 --categories attachments,exports,plugins,workspace
    python tools/storage_migrate.py --direction s3-to-local --categories attachments --delete
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from polyopus.config import load_settings  # noqa: E402
from polyopus.domains.storage import migrate as storage_migrate  # noqa: E402
from polyopus.platform.db.connection import connect_runtime  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="storage_migrate")
    parser.add_argument(
        "--direction",
        choices=("local-to-s3", "s3-to-local"),
        required=True,
    )
    parser.add_argument(
        "--categories",
        default=",".join(storage_migrate.CATEGORIES),
        help="comma list: attachments,exports,plugins,workspace",
    )
    parser.add_argument("--tenant", default="default")
    parser.add_argument(
        "--delete", action="store_true",
        help="propagate deletions (tombstones) to the target store",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    categories = tuple(
        item.strip() for item in args.categories.split(",") if item.strip()
    )
    settings = load_settings()
    conn = connect_runtime(settings.resolved_database_target())
    try:
        result = storage_migrate.migrate_files(
            conn,
            tenant_id=args.tenant,
            settings=settings,
            direction=args.direction.replace("-", "_"),
            categories=categories,
            delete=bool(args.delete),
            dry_run=bool(args.dry_run),
        )
    finally:
        conn.close()
    summary = storage_migrate.result_view(result)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
