"""Read the Maps engine's per-job CSVs into the unified database.

The engine is untouched: it keeps writing one CSV per job, and this importer is
the only thing that reads them.

Scraped values never leave the file: this prints counts only (see CLAUDE.md).
"""

from __future__ import annotations

import argparse
import csv
import os
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from shared.db import MAPS_DATA_DIR, SessionLocal, init_db, load_env
from shared.models import Company, MapImport

SOCIALS = ("instagram", "facebook", "linkedin", "tiktok", "youtube", "x")


def dedup_key(row: dict) -> str:
    """A stable identity for a listing: Google's ids first, name+address last."""
    for field in ("place_id", "data_id", "cid"):
        value = (row.get(field) or "").strip()
        if value:
            return f"{field}:{value}"
    name = (row.get("title") or "").strip().lower()
    address = (row.get("address") or "").strip().lower()
    return f"name:{name}|{address}"


def _number(value, cast):
    text = (value or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return cast(float(text))
    except ValueError:
        return None


def _socials(row: dict) -> str:
    found = {name: row[name].strip() for name in SOCIALS if (row.get(name) or "").strip()}
    return json.dumps(found, ensure_ascii=False) if found else ""


def _categories(row: dict) -> str:
    raw = (row.get("categories") or "").strip()
    if not raw:
        return ""
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    return json.dumps(parts, ensure_ascii=False)


def import_csv(session: Session, path: Path) -> tuple[int, int, int]:
    """Upsert every row of one job CSV. Returns (new, updated, seen)."""
    new = updated = seen = 0
    job_id = path.stem
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            name = (row.get("title") or "").strip()
            if not name:
                continue
            seen += 1
            key = dedup_key(row)
            company = session.execute(
                select(Company).where(Company.dedup_key == key)
            ).scalar_one_or_none()
            if company is None:
                company = Company(dedup_key=key)
                session.add(company)
                new += 1
            else:
                updated += 1
            company.place_id = (row.get("place_id") or "").strip()
            company.name = name
            company.category = (row.get("category") or "").strip()
            company.categories = _categories(row)
            company.address = (row.get("address") or "").strip()
            company.phone = (row.get("phone") or "").strip()
            company.emails = (row.get("emails") or "").strip()
            company.website = (row.get("website") or "").strip()
            company.rating = _number(row.get("review_rating"), float)
            company.review_count = _number(row.get("review_count"), int)
            company.lat = _number(row.get("latitude"), float)
            company.lon = _number(row.get("longitude"), float)
            company.socials = _socials(row)
            company.maps_url = (row.get("link") or "").strip()
            company.job_id = job_id
            company.search_query = (row.get("input_id") or "").strip()
    return new, updated, seen


def run(session: Session, data_dir: Path | None = None) -> dict:
    """Import every new or changed CSV in the engine's data folder."""
    data_dir = Path(data_dir) if data_dir else MAPS_DATA_DIR
    totals = {"files": 0, "new": 0, "updated": 0, "seen": 0}
    if not data_dir.is_dir():
        return totals
    for path in sorted(data_dir.glob("*.csv")):
        size = path.stat().st_size
        record = session.execute(
            select(MapImport).where(MapImport.file_name == path.name)
        ).scalar_one_or_none()
        if record is not None and record.size == size:
            continue
        new, updated, seen = import_csv(session, path)
        if record is None:
            record = MapImport(file_name=path.name)
            session.add(record)
        record.job_id = path.stem
        record.size = size
        record.rows_seen = seen
        record.rows_new = new
        record.rows_updated = updated
        totals["files"] += 1
        totals["new"] += new
        totals["updated"] += updated
        totals["seen"] += seen
    session.commit()
    return totals


def main() -> int:
    parser = argparse.ArgumentParser(description="Import Maps job CSVs into data/leads.db")
    parser.add_argument("--data-dir", default=None, help="default: services/maps/.engine/data")
    parser.add_argument("--no-push", action="store_true", help="não envia para a VPS")
    args = parser.parse_args()
    load_env()
    init_db()
    with SessionLocal() as session:
        totals = run(session, args.data_dir)
    print(
        f"files={totals['files']} new={totals['new']} "
        f"updated={totals['updated']} seen={totals['seen']}"
    )
    # Coleta do Maps é local; o portal é na VPS. Com a chave configurada, publica sozinho.
    url = os.environ.get("LEADS_INGEST_URL", "")
    key = os.environ.get("LEADS_INGEST_KEY", "")
    if not args.no_push and url and key:
        from shared.push_companies import push

        pushed = push(url, key)
        print(
            f"vps: enviadas={pushed['sent']} novos={pushed['created']} "
            f"atualizados={pushed['updated']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
