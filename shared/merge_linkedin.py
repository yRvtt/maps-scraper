"""One-off: copy the old LinkedIn SQLite file into data/leads.db.

Safe to run twice: every insert is INSERT OR IGNORE over the same rows.
Run: python -m shared.merge_linkedin [--from data/linkedin/linkedin_profiles.db]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys

from shared.db import DB_PATH, REPO_ROOT

LINKEDIN_SRC = REPO_ROOT / "services" / "linkedin"
TABLES = [
    "skills",
    "profiles",
    "experiences",
    "educations",
    "profile_skills",
    "scrape_queue",
    "scrape_runs",
    "daily_quota_usage",
    "search_campaigns",
]


def ensure_tables() -> None:
    """Create the LinkedIn tables in the unified file, using its own models."""
    sys.path.insert(0, str(LINKEDIN_SRC))
    from src import models  # noqa: WPS433

    from shared.db import engine

    models.Base.metadata.create_all(engine)


def merge(source: str | None = None) -> dict:
    ensure_tables()
    source_path = source or str(REPO_ROOT / "data" / "linkedin" / "linkedin_profiles.db")
    totals: dict[str, int] = {}
    destination = sqlite3.connect(DB_PATH)
    try:
        destination.execute("ATTACH DATABASE ? AS old", (source_path,))
        for table in TABLES:
            columns = [row[1] for row in destination.execute(f'PRAGMA old.table_info("{table}")')]
            if not columns:
                totals[table] = 0
                continue
            names = ",".join(f'"{column}"' for column in columns)
            before = destination.execute(f'SELECT count(*) FROM main."{table}"').fetchone()[0]
            destination.execute(
                f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM old."{table}"'
            )
            after = destination.execute(f'SELECT count(*) FROM main."{table}"').fetchone()[0]
            totals[table] = after - before
        destination.commit()
        destination.execute("DETACH DATABASE old")
    finally:
        destination.close()
    return totals


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="source", default=None)
    args = parser.parse_args()
    print(merge(args.source))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
