"""Exporta os perfis do banco local em JSONL para sincronizar com a VPS.

Uso: python -m shared.export_profiles  (grava data/perfis-export.jsonl e imprime o total)
"""

from __future__ import annotations

import sys
from pathlib import Path

from shared.db import REPO_ROOT

LINKEDIN_DIR = REPO_ROOT / "services" / "linkedin"


def export(output: Path | None = None) -> tuple[Path, int]:
    sys.path.insert(0, str(LINKEDIN_DIR))
    from src.config import load_settings
    from src.database import Database
    from src.repository import export_profiles

    settings = load_settings()
    db = Database(settings.resolved_database_url())
    db.create_tables()
    target = output or (REPO_ROOT / "data" / "perfis-export.jsonl")
    target.parent.mkdir(parents=True, exist_ok=True)
    with db.session() as session:
        total = export_profiles(session, target, fmt="jsonl")
    return target, total


def main() -> int:
    path, total = export()
    print(f"exportados={total} arquivo={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
