"""Offline self-check for the Maps importer. Run: python -m shared.test_import_maps"""

from __future__ import annotations

import csv
import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="leads-import-"))
os.environ["LEADS_DATABASE_URL"] = f"sqlite:///{(TMP / 'test.db').as_posix()}"

from sqlalchemy import func, select  # noqa: E402

from shared import import_maps  # noqa: E402
from shared.db import SessionLocal, init_db  # noqa: E402
from shared.models import Company, MapImport  # noqa: E402

HEADER = [
    "input_id", "link", "title", "category", "address", "website", "phone",
    "review_count", "review_rating", "latitude", "longitude", "place_id",
    "data_id", "cid", "emails", "instagram",
]


def write_job(data_dir: Path, name: str, rows: list[dict]) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / f"{name}.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=HEADER, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def main() -> int:
    init_db()
    data_dir = TMP / "engine-data"
    base = {
        "input_id": "dentista sao paulo",
        "link": "https://maps.example/a",
        "category": "Dentista",
        "address": "Rua A, 1 - Centro, Sao Paulo",
        "website": "https://a.example",
        "phone": "+55 11 1111-1111",
        "review_count": "12",
        "review_rating": "4,8",
        "latitude": "-23,55",
        "longitude": "-46,63",
        "place_id": "PLACE-A",
        "data_id": "0x0:0xa",
        "emails": "contato@a.example",
        "instagram": "https://instagram.com/a",
    }
    write_job(data_dir, "job-1", [dict(base, title="Clinica A"), dict(base, title="", place_id="PLACE-EMPTY")])

    with SessionLocal() as session:
        first = import_maps.run(session, data_dir)
        assert first == {"files": 1, "new": 1, "updated": 0, "seen": 1}, first
        again = import_maps.run(session, data_dir)
        assert again["files"] == 0, again  # unchanged file is skipped
        assert session.scalar(select(func.count()).select_from(Company)) == 1

    # Same place_id in a second job updates instead of duplicating.
    write_job(data_dir, "job-2", [dict(base, title="Clinica A Renomeada", review_rating="4.9")])
    with SessionLocal() as session:
        second = import_maps.run(session, data_dir)
        assert second == {"files": 1, "new": 0, "updated": 1, "seen": 1}, second
        assert session.scalar(select(func.count()).select_from(Company)) == 1
        company = session.execute(select(Company)).scalar_one()
        assert company.name == "Clinica A Renomeada"
        assert company.rating == 4.9
        assert company.phone == "+55 11 1111-1111"
        assert "instagram" in company.socials
        assert company.emails == "contato@a.example"
        assert session.scalar(select(func.count()).select_from(MapImport)) == 2

    # A row without any Google id falls back to name+address.
    write_job(data_dir, "job-3", [{"title": "Sem Id", "address": "Rua B, 2", "place_id": ""}])
    with SessionLocal() as session:
        third = import_maps.run(session, data_dir)
        assert third["new"] == 1, third
        assert session.scalar(select(func.count()).select_from(Company)) == 2

    print("ok importer")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
