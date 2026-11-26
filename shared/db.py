"""One SQLite file for both scrapers.

`data/` is gitignored, so scraped rows never reach the repo. Both scrapers and
the portal point here; nothing else owns the database file.
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DB_PATH = DATA_DIR / "leads.db"
APP_WEB_DIR = REPO_ROOT / "app" / "web"
# The Maps engine writes one CSV per job here; it is the only input we read.
MAPS_DATA_DIR = REPO_ROOT / "services" / "maps" / ".engine" / "data"


class Base(DeclarativeBase):
    pass


def database_url() -> str:
    return os.environ.get("LEADS_DATABASE_URL") or f"sqlite:///{DB_PATH.as_posix()}"


def load_env() -> None:
    """Lê o .env da raiz (sem dependência) sem sobrescrever o que já está no ambiente."""
    path = REPO_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


engine = create_engine(database_url(), future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    from shared import models  # noqa: F401  (registers the tables)

    Base.metadata.create_all(engine)
