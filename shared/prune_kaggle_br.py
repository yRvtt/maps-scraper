"""Remove da base os perfis do dataset Kaggle que não são de tecnologia.

Mantém tudo o que veio da coleta própria e só mexe em source='kaggle:proxycurl-br'.
Uso: python -m shared.prune_kaggle_br [--dry-run]
"""

from __future__ import annotations

import argparse

from sqlalchemy import text

from shared.db import SessionLocal, init_db

TECH_TERMS = (
    "desenvolvedor", "developer", "engenheir", "engineer", "software", "dados", "data",
    "analista de ti", "ti ", "devops", "suporte", "programador", "full stack", "backend",
    "frontend", "front-end", "qa", "teste", "cloud", "infra", "seguranca", "security",
    "tecnologia", "sistemas", "arquiteto", "mobile", "react", "python", "java", "sql",
)

PREDICATE = " or ".join(
    f"lower(coalesce(headline,'')) like '%{term}%' or lower(coalesce(current_role,'')) like '%{term}%'"
    for term in TECH_TERMS
)


def run(dry_run: bool = False) -> dict:
    init_db()
    with SessionLocal() as session:
        total = session.execute(
            text("select count(*) from profiles where source = 'kaggle:proxycurl-br'")
        ).scalar()
        keep = session.execute(
            text(f"select count(*) from profiles where source = 'kaggle:proxycurl-br' and ({PREDICATE})")
        ).scalar()
        drop = (total or 0) - (keep or 0)
        if not dry_run and drop:
            ids = [
                row[0]
                for row in session.execute(
                    text(
                        f"select id from profiles where source = 'kaggle:proxycurl-br' and not ({PREDICATE})"
                    )
                )
            ]
            for chunk_start in range(0, len(ids), 500):
                chunk = ids[chunk_start : chunk_start + 500]
                placeholders = ",".join(str(int(value)) for value in chunk)
                session.execute(text(f"delete from experiences where profile_id in ({placeholders})"))
                session.execute(text(f"delete from educations where profile_id in ({placeholders})"))
                session.execute(text(f"delete from profile_skills where profile_id in ({placeholders})"))
                session.execute(text(f"delete from profiles where id in ({placeholders})"))
            session.commit()
        remaining = session.execute(text("select count(*) from profiles")).scalar()
    return {"total_kaggle": total, "tech_kaggle": keep, "removed": 0 if dry_run else drop, "profiles_total": remaining}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(run(args.dry_run))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
