"""Importers for URL lists (TXT/CSV) and pre-collected profile datasets (JSON/JSONL/CSV)."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from .normalizer import normalize_profile_payload
from .repository import EnqueueSummary, enqueue_urls, upsert_profile

URL_COLUMN_CANDIDATES = (
    "linkedin_url",
    "linkedinurl",
    "profile_url",
    "profileurl",
    "url",
    "linkedin",
    "link",
    "public_id",
)


@dataclass
class ProfileImportSummary:
    created: int = 0
    updated: int = 0
    invalid: int = 0


def import_urls_from_file(
    session: Session,
    file_path: Path | str,
    *,
    priority: int = 100,
    tags: str | None = None,
    refresh_days: int = 30,
    force: bool = False,
) -> EnqueueSummary:
    """Read LinkedIn URLs from a .txt or .csv file and enqueue them with deduplication."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Arquivo nao encontrado: {path}")

    urls: list[str] = []
    suffix = path.suffix.lower()

    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                lower_map = {name.strip().lower(): name for name in reader.fieldnames if name}
                col = next((lower_map[c] for c in URL_COLUMN_CANDIDATES if c in lower_map), None)
                if col is None:
                    # Fallback to first column
                    col = reader.fieldnames[0]
                for row in reader:
                    val = (row.get(col) or "").strip()
                    if val:
                        urls.append(val)
    else:
        with path.open("r", encoding="utf-8-sig") as f:
            for line in f:
                val = line.strip()
                if val and not val.startswith("#"):
                    urls.append(val)

    return enqueue_urls(
        session,
        urls,
        priority=priority,
        tags=tags,
        refresh_days=refresh_days,
        force=force,
    )


def _read_profile_records(path: Path) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        records: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
        return records

    if suffix == ".json":
        with path.open("r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            for key in ("items", "profiles", "data", "results"):
                if isinstance(data.get(key), list):
                    return [item for item in data[key] if isinstance(item, dict)]
            return [data]
        return []

    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            # Handle official LinkedIn Connections.csv which often has 3 note lines before headers
            lines = f.readlines()
        start_idx = 0
        for idx, line in enumerate(lines[:10]):
            low = line.lower()
            if any(k in low for k in ("url", "linkedin", "first name", "full_name", "public_id")):
                start_idx = idx
                break
        reader = csv.DictReader(lines[start_idx:])
        return [dict(row) for row in reader]

    raise ValueError(f"Formato nao suportado para importacao de perfis: {suffix} (use .json, .jsonl ou .csv)")


def import_profiles_from_file(
    session: Session,
    file_path: Path | str,
    *,
    source: str = "file_import",
    tags: str | None = None,
) -> ProfileImportSummary:
    """Import already-collected LinkedIn profiles from JSON, JSONL, or CSV directly into the DB."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Arquivo nao encontrado: {path}")

    records = _read_profile_records(path)
    summary = ProfileImportSummary()

    for raw in records:
        try:
            norm = normalize_profile_payload(raw, source=source, tags=tags)
            _, created = upsert_profile(session, norm)
            if created:
                summary.created += 1
            else:
                summary.updated += 1
        except ValueError:
            summary.invalid += 1

    return summary
