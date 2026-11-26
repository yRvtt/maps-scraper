"""Importa o dataset público do Kaggle (Proxycurl, 10k perfis BR) para o banco.

Fonte: kaggle.com/datasets/proxycurl/linkedin-dataset-brazil-people-profiles
Uso:   python -m shared.import_kaggle_br <arquivo.jsonl> [--limit N]

Mapeia o schema da Proxycurl direto para o NormalizedProfile e usa o upsert
existente, então a dedup por linkedin_url funciona igual à coleta.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote

from shared.db import REPO_ROOT

LINKEDIN_DIR = REPO_ROOT / "services" / "linkedin"


def _text(value) -> str | None:
    if not isinstance(value, str):
        return value
    clean = html.unescape(value).strip()
    return clean or None


def _date(value) -> str | None:
    if not isinstance(value, dict):
        return None
    year = value.get("year")
    month = value.get("month")
    if year and month:
        return f"{year}-{int(month):02d}" if str(month).isdigit() else f"{year} {month}"
    return str(year) if year else None


def build_profile(record: dict):
    from src.normalizer import (
        normalize_linkedin_url,
        NormalizedEducation,
        NormalizedExperience,
        NormalizedProfile,
    )

    raw_slug = (record.get("public_identifier") or "").strip()
    if not raw_slug:
        return None
    # O dataset vem percent-encoded (%C3%A1lex-...) e com HTML escapado.
    slug = unquote(raw_slug).strip().strip("/")
    # LinkedIn usa slug ASCII: "álef" -> "alef".
    slug = "".join(
        char for char in unicodedata.normalize("NFKD", slug) if not unicodedata.combining(char)
    )
    public_id, url = normalize_linkedin_url(slug)
    # Nome estilizado com cir�lico/grego/emoji gera slug que n�o existe no LinkedIn.
    if not public_id or not re.fullmatch(r"[a-z0-9-]+", public_id):
        return None

    experiences = []
    for item in record.get("experiences") or []:
        if not isinstance(item, dict):
            continue
        experiences.append(
            NormalizedExperience(
                company_name=_text(item.get("company")),
                company_url=item.get("company_linkedin_profile_url"),
                title=_text(item.get("title")),
                location=_text(item.get("location")),
                start_date=_date(item.get("starts_at")),
                end_date=_date(item.get("ends_at")),
                is_current=bool(item.get("ends_at") is None and item.get("starts_at")),
                description=item.get("description"),
            )
        )

    educations = []
    for item in record.get("education") or []:
        if not isinstance(item, dict):
            continue
        educations.append(
            NormalizedEducation(
                school_name=_text(item.get("school")),
                degree=_text(item.get("degree_name")),
                field_of_study=_text(item.get("field_of_study")),
                start_year=str((item.get("starts_at") or {}).get("year") or "") or None,
                end_year=str((item.get("ends_at") or {}).get("year") or "") or None,
            )
        )

    current = next((exp for exp in experiences if exp.is_current), experiences[0] if experiences else None)
    location = (
        ", ".join(
            _text(part) for part in (record.get("city"), record.get("state"), record.get("country_full_name")) if part
        )
        or None
    )

    return NormalizedProfile(
        public_id=slug,
        linkedin_url=url,
        full_name=_text(record.get("full_name")),
        first_name=_text(record.get("first_name")),
        last_name=_text(record.get("last_name")),
        headline=_text(record.get("headline")),
        about=_text(record.get("summary")),
        location=location,
        country=record.get("country_full_name") or record.get("country"),
        current_company=current.company_name if current else None,
        current_role=current.title if current else None,
        profile_pic_url=record.get("profile_pic_url"),
        connections_count=record.get("connections"),
        experiences=experiences,
        educations=educations,
        skills=[],
        source="kaggle:proxycurl-br",
        tags="kaggle-br",
    )


TECH_TERMS = (
    "desenvolvedor", "developer", "engenheir", "engineer", "software", "dados", "data",
    "analista de ti", "devops", "suporte", "programador", "full stack", "backend",
    "frontend", "front-end", "qa", "teste", "cloud", "infra", "seguranca", "security",
    "tecnologia", "sistemas", "arquiteto", "mobile", "react", "python", "java", "sql",
)


def _is_tech(profile) -> bool:
    haystack = f"{profile.headline or ''} {profile.current_role or ''}".lower()
    return any(term in haystack for term in TECH_TERMS)


def run(path: Path, limit: int | None = None, tech_only: bool = False) -> tuple[int, int, int]:
    sys.path.insert(0, str(LINKEDIN_DIR))
    from src.config import load_settings
    from src.database import Database
    from src.repository import upsert_profile

    settings = load_settings()
    db = Database(settings.resolved_database_url())
    db.create_tables()

    created = updated = skipped = 0
    with db.session() as session:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if limit is not None and index >= limit:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    profile = build_profile(record)
                except Exception:
                    skipped += 1
                    continue
                if profile is None or (tech_only and not _is_tech(profile)):
                    skipped += 1
                    continue
                try:
                    _, is_new = upsert_profile(session, profile)
                except Exception:
                    skipped += 1
                    continue
                created += int(is_new)
                updated += int(not is_new)
        session.commit()
    return created, updated, skipped


def main() -> int:
    parser = argparse.ArgumentParser(description="Importa o dataset do Kaggle (Proxycurl BR)")
    parser.add_argument("file")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--tech-only", action="store_true")
    args = parser.parse_args()
    created, updated, skipped = run(Path(args.file), args.limit, args.tech_only)
    print(f"novos={created} atualizados={updated} ignorados={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
