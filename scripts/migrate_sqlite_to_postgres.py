"""Copy the app tables from the local SQLite file into PostgreSQL.

Target is the server from POSTGRES_* in .env (or DATABASE_URL if it is a
PostgreSQL URL). Missing tables are created first. Rows whose primary key
already exists in PostgreSQL are skipped, so the script can be re-run safely.
Nothing is deleted from either database.

Usage (from qpg-generator/):
    python scripts/migrate_sqlite_to_postgres.py --dry-run     # read-only: show what would be copied
    python scripts/migrate_sqlite_to_postgres.py               # copy
    python scripts/migrate_sqlite_to_postgres.py --sqlite other.db
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func, inspect, select  # noqa: E402
from sqlalchemy.dialects.postgresql import insert  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.models.base import Base  # noqa: E402

# Register every model on Base.metadata
import app.models.answer_key  # noqa: E402,F401
import app.models.book  # noqa: E402,F401
import app.models.book_chapter  # noqa: E402,F401
import app.models.chunk  # noqa: E402,F401
import app.models.document  # noqa: E402,F401
import app.models.exam  # noqa: E402,F401
import app.models.job  # noqa: E402,F401
import app.models.question_paper  # noqa: E402,F401
import app.models.user  # noqa: E402,F401


def target_url() -> str:
    """Synchronous (psycopg) URL for the target PostgreSQL server."""
    if settings.database_url.startswith(("postgresql", "postgres")):
        scheme, rest = settings.database_url.split("://", 1)
        return f"postgresql+psycopg://{rest}"
    if not settings.postgres_password:
        sys.exit("No PostgreSQL configured: set POSTGRES_* (with POSTGRES_PASSWORD) or DATABASE_URL in .env")
    return settings.postgres_sqlalchemy_url("psycopg")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sqlite", default="question_paper.db", help="Path to the SQLite file")
    parser.add_argument("--dry-run", action="store_true", help="Only report; write nothing")
    args = parser.parse_args()

    sqlite_path = Path(args.sqlite)
    if not sqlite_path.exists():
        sys.exit(f"SQLite file not found: {sqlite_path}")

    source = create_engine(f"sqlite:///{sqlite_path}")
    target = create_engine(target_url())
    print(f"Source: {sqlite_path}")
    print(f"Target: {settings.postgres_host}:{settings.postgres_port}/{settings.postgres_db}"
          f"{'  (dry run)' if args.dry_run else ''}\n")

    source_tables = set(inspect(source).get_table_names())
    target_tables = set(inspect(target).get_table_names())

    # Same table name but different columns would mean the target table isn't ours
    for table in Base.metadata.sorted_tables:
        if table.name in target_tables:
            existing = {c["name"] for c in inspect(target).get_columns(table.name)}
            missing = {c.name for c in table.columns} - existing
            if missing:
                sys.exit(f"Target table '{table.name}' exists but lacks columns {sorted(missing)}; "
                         "it may belong to another app. Aborting without changes.")

    if not args.dry_run:
        Base.metadata.create_all(target)
        print("Tables created where missing.\n")

    print(f"{'table':<22}{'sqlite rows':>12}{'in postgres':>13}{'copied':>9}")
    total_copied = 0
    for table in Base.metadata.sorted_tables:  # parents before children (foreign keys)
        if table.name not in source_tables:
            continue

        # Only columns present in both the SQLite table and the current model
        sqlite_columns = {c["name"] for c in inspect(source).get_columns(table.name)}
        columns = [c for c in table.columns if c.name in sqlite_columns]
        with source.connect() as src:
            rows = [dict(r) for r in src.execute(select(*columns)).mappings()]

        before = 0
        if table.name in target_tables or not args.dry_run:
            with target.connect() as tgt:
                before = tgt.execute(select(func.count()).select_from(table)).scalar()

        copied = 0
        if rows and not args.dry_run:
            with target.begin() as tgt:
                tgt.execute(insert(table).values(rows).on_conflict_do_nothing())
                after = tgt.execute(select(func.count()).select_from(table)).scalar()
            copied = after - before
        total_copied += copied

        print(f"{table.name:<22}{len(rows):>12}{before:>13}{copied:>9}")

    if args.dry_run:
        print("\nDry run: nothing was written. Run without --dry-run to copy.")
    else:
        print(f"\nCopied {total_copied} row(s). Rows already in PostgreSQL were left unchanged.")


if __name__ == "__main__":
    main()
