"""Remove perfis sem nenhuma skill (regra do produto: skill é o critério de entrada).

Uso: python -m shared.prune_no_skills [--dry-run]
"""

from __future__ import annotations

import argparse

from sqlalchemy import text

from shared.db import SessionLocal, init_db


def run(dry_run: bool = False) -> dict:
    init_db()
    with SessionLocal() as session:
        ids = [
            row[0]
            for row in session.execute(
                text(
                    "select p.id from profiles p where not exists "
                    "(select 1 from profile_skills ps where ps.profile_id = p.id)"
                )
            )
        ]
        if not dry_run and ids:
            for start in range(0, len(ids), 500):
                chunk = ",".join(str(int(value)) for value in ids[start : start + 500])
                session.execute(text(f"delete from experiences where profile_id in ({chunk})"))
                session.execute(text(f"delete from educations where profile_id in ({chunk})"))
                session.execute(text(f"delete from profiles where id in ({chunk})"))
            session.commit()
        total = session.execute(text("select count(*) from profiles")).scalar()
    return {"sem_skills": len(ids), "removidos": 0 if dry_run else len(ids), "total": total}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(run(args.dry_run))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
