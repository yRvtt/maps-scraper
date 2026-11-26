"""Database repository: deduplicated UPSERT, persistent 24/7 queue, search & export."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .models import (
    DailyQuotaUsage,
    Education,
    Experience,
    Profile,
    ProfileSkill,
    ScrapeQueue,
    ScrapeRun,
    SearchCampaign,
    Skill,
    utcnow,
)
from .normalizer import NormalizedProfile, normalize_linkedin_url


@dataclass
class EnqueueSummary:
    added: int = 0
    skipped_existing_queue: int = 0
    skipped_fresh_profile: int = 0
    requeued: int = 0
    invalid: int = 0


def _merge_tags(existing: str | None, incoming: str | None) -> str | None:
    parts: list[str] = []
    seen: set[str] = set()
    for raw in (existing, incoming):
        if not raw:
            continue
        for token in raw.split(","):
            t = token.strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                parts.append(t)
    return ", ".join(parts) if parts else None


def _ensure_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def upsert_profile(session: Session, data: NormalizedProfile) -> tuple[Profile, bool]:
    """Insert or update a normalized profile with full child tables (deduplicated)."""
    existing = session.scalar(
        select(Profile)
        .options(
            selectinload(Profile.experiences),
            selectinload(Profile.educations),
            selectinload(Profile.profile_skills),
        )
        .where(
            or_(
                Profile.public_id == data.public_id,
                Profile.linkedin_url == data.linkedin_url,
            )
        )
    )

    now = utcnow()
    created = existing is None
    profile = existing or Profile(
        public_id=data.public_id,
        linkedin_url=data.linkedin_url,
        first_seen_at=now,
    )

    # Preserve non-null existing fields when incoming record is sparser
    def _prefer(new_val: Any, old_val: Any) -> Any:
        return new_val if new_val not in (None, "") else old_val

    profile.public_id = data.public_id
    profile.linkedin_url = data.linkedin_url
    profile.full_name = _prefer(data.full_name, profile.full_name)
    profile.first_name = _prefer(data.first_name, profile.first_name)
    profile.last_name = _prefer(data.last_name, profile.last_name)
    profile.headline = _prefer(data.headline, profile.headline)
    profile.about = _prefer(data.about, profile.about)
    profile.location = _prefer(data.location, profile.location)
    profile.country = _prefer(data.country, profile.country)
    profile.industry = _prefer(data.industry, profile.industry)
    profile.current_company = _prefer(data.current_company, profile.current_company)
    profile.current_role = _prefer(data.current_role, profile.current_role)
    profile.email = _prefer(data.email, profile.email)
    profile.website = _prefer(data.website, profile.website)
    profile.profile_pic_url = _prefer(data.profile_pic_url, profile.profile_pic_url)
    profile.connections_count = (
        data.connections_count if data.connections_count is not None else profile.connections_count
    )
    profile.followers_count = (
        data.followers_count if data.followers_count is not None else profile.followers_count
    )
    profile.source = data.source or profile.source or "unknown"
    profile.tags = _merge_tags(profile.tags, data.tags)
    if data.raw_json:
        profile.raw_json = data.raw_json
    profile.last_updated_at = now

    if created:
        session.add(profile)
        session.flush()

    if data.experiences:
        profile.experiences.clear()
        session.flush()
        for idx, exp in enumerate(data.experiences):
            profile.experiences.append(
                Experience(
                    position_order=idx,
                    company_name=exp.company_name,
                    company_url=exp.company_url,
                    title=exp.title,
                    location=exp.location,
                    start_date=exp.start_date,
                    end_date=exp.end_date,
                    is_current=exp.is_current,
                    description=exp.description,
                )
            )

    if data.educations:
        profile.educations.clear()
        session.flush()
        for idx, edu in enumerate(data.educations):
            profile.educations.append(
                Education(
                    position_order=idx,
                    school_name=edu.school_name,
                    degree=edu.degree,
                    field_of_study=edu.field_of_study,
                    start_year=edu.start_year,
                    end_year=edu.end_year,
                )
            )

    if data.skills:
        existing_skill_ids = set(
            session.scalars(
                select(ProfileSkill.skill_id).where(ProfileSkill.profile_id == profile.id)
            ).all()
        )
        for skill_name in data.skills:
            clean = skill_name.strip()
            if not clean:
                continue
            # SQLite's lower() is ASCII-only: "Ética" não casa com "ética".
            # Compara exato, depois sem caixa e, se ainda assim colidir, reaproveita a linha.
            skill = session.scalar(select(Skill).where(Skill.name == clean))
            if skill is None:
                skill = session.scalar(
                    select(Skill).where(func.lower(Skill.name) == clean.lower())
                )
            if skill is None:
                try:
                    with session.begin_nested():
                        skill = Skill(name=clean)
                        session.add(skill)
                        session.flush()
                except IntegrityError:
                    skill = session.scalar(select(Skill).where(Skill.name == clean))
                    if skill is None:
                        raise
            if skill.id not in existing_skill_ids:
                profile.profile_skills.append(ProfileSkill(skill_id=skill.id))
                existing_skill_ids.add(skill.id)

    session.flush()
    return profile, created


def enqueue_urls(
    session: Session,
    urls: Iterable[str],
    *,
    priority: int = 100,
    tags: str | None = None,
    refresh_days: int = 30,
    force: bool = False,
) -> EnqueueSummary:
    """Validate, canonicalize, deduplicate, and enqueue LinkedIn profile URLs."""
    summary = EnqueueSummary()
    seen_in_batch: set[str] = set()
    now = utcnow()
    fresh_cutoff = now - timedelta(days=max(0, refresh_days))

    for raw in urls:
        raw_str = (raw or "").strip()
        if not raw_str or raw_str.startswith("#"):
            continue
        try:
            public_id, canonical = normalize_linkedin_url(raw_str)
        except ValueError:
            summary.invalid += 1
            continue

        if public_id in seen_in_batch:
            summary.skipped_existing_queue += 1
            continue
        seen_in_batch.add(public_id)

        if not force and refresh_days > 0:
            existing_profile = session.scalar(
                select(Profile).where(Profile.public_id == public_id)
            )
            if existing_profile is not None:
                updated = _ensure_aware_utc(existing_profile.last_updated_at)
                if updated is not None and updated >= fresh_cutoff:
                    summary.skipped_fresh_profile += 1
                    continue

        existing_item = session.scalar(
            select(ScrapeQueue).where(ScrapeQueue.public_id == public_id)
        )
        if existing_item is None:
            session.add(
                ScrapeQueue(
                    public_id=public_id,
                    linkedin_url=canonical,
                    status="pending",
                    priority=priority,
                    tags=tags,
                )
            )
            summary.added += 1
        elif existing_item.status in ("failed", "done") and (force or existing_item.status == "failed"):
            existing_item.status = "pending"
            existing_item.priority = min(existing_item.priority, priority)
            existing_item.tags = _merge_tags(existing_item.tags, tags)
            existing_item.attempts = 0
            existing_item.last_error = None
            existing_item.next_retry_at = None
            existing_item.locked_at = None
            summary.requeued += 1
        else:
            existing_item.tags = _merge_tags(existing_item.tags, tags)
            summary.skipped_existing_queue += 1

    session.flush()
    return summary


def recover_stale_locks(session: Session, stale_minutes: int = 30) -> int:
    """Release items stuck in 'processing' state after an unexpected crash/reboot."""
    cutoff = utcnow() - timedelta(minutes=max(1, stale_minutes))
    stale_items = session.scalars(
        select(ScrapeQueue).where(
            ScrapeQueue.status == "processing",
            or_(ScrapeQueue.locked_at.is_(None), ScrapeQueue.locked_at < cutoff),
        )
    ).all()

    for item in stale_items:
        item.status = "pending"
        item.locked_at = None
    session.flush()
    return len(stale_items)


def claim_next_batch(session: Session, limit: int = 5) -> list[ScrapeQueue]:
    """Claim the next batch of eligible pending URLs ordered by priority."""
    now = utcnow()
    items = session.scalars(
        select(ScrapeQueue)
        .where(
            ScrapeQueue.status == "pending",
            or_(ScrapeQueue.next_retry_at.is_(None), ScrapeQueue.next_retry_at <= now),
        )
        .order_by(ScrapeQueue.priority.asc(), ScrapeQueue.id.asc())
        .limit(limit)
    ).all()

    for item in items:
        item.status = "processing"
        item.locked_at = now
    session.flush()
    return list(items)


def release_to_pending(session: Session, item_ids: Iterable[int]) -> None:
    ids = list(item_ids)
    if not ids:
        return
    items = session.scalars(select(ScrapeQueue).where(ScrapeQueue.id.in_(ids))).all()
    for item in items:
        if item.status == "processing":
            item.status = "pending"
            item.locked_at = None
    session.flush()


def mark_queue_done(session: Session, item_id: int) -> None:
    item = session.get(ScrapeQueue, item_id)
    if item:
        now = utcnow()
        item.status = "done"
        item.locked_at = None
        item.last_error = None
        item.completed_at = now
        session.flush()


def mark_queue_failed(
    session: Session,
    item_id: int,
    error_message: str,
    *,
    max_retries: int = 3,
    backoff_seconds: int = 300,
) -> str:
    """Record failure; schedules retry with exponential backoff until max_retries."""
    item = session.get(ScrapeQueue, item_id)
    if not item:
        return "missing"

    item.attempts += 1
    item.last_error = error_message[:2000]
    item.locked_at = None

    if item.attempts < max_retries:
        delay = backoff_seconds * (2 ** (item.attempts - 1))
        item.status = "pending"
        item.next_retry_at = utcnow() + timedelta(seconds=delay)
    else:
        item.status = "failed"
        item.next_retry_at = None

    session.flush()
    return item.status


def get_daily_profiles_used(session: Session, provider: str, target_date: date | None = None) -> int:
    day = target_date or datetime.now(timezone.utc).date()
    row = session.scalar(
        select(DailyQuotaUsage).where(
            DailyQuotaUsage.usage_date == day,
            DailyQuotaUsage.provider == provider,
        )
    )
    return row.profiles_fetched if row else 0


def get_monthly_profiles_used(session: Session, provider: str, target_date: date | None = None) -> int:
    day = target_date or datetime.now(timezone.utc).date()
    month_start = day.replace(day=1)
    total = session.scalar(
        select(func.coalesce(func.sum(DailyQuotaUsage.profiles_fetched), 0)).where(
            DailyQuotaUsage.provider == provider,
            DailyQuotaUsage.usage_date >= month_start,
            DailyQuotaUsage.usage_date <= day,
        )
    )
    return int(total or 0)


def record_daily_usage(
    session: Session,
    provider: str,
    profiles_fetched: int,
    estimated_usd: float = 0.0,
    target_date: date | None = None,
) -> DailyQuotaUsage:
    day = target_date or datetime.now(timezone.utc).date()
    row = session.scalar(
        select(DailyQuotaUsage).where(
            DailyQuotaUsage.usage_date == day,
            DailyQuotaUsage.provider == provider,
        )
    )
    if row is None:
        row = DailyQuotaUsage(
            usage_date=day,
            provider=provider,
            profiles_fetched=profiles_fetched,
            estimated_usd=estimated_usd,
        )
        session.add(row)
    else:
        row.profiles_fetched += profiles_fetched
        row.estimated_usd += estimated_usd
        row.updated_at = utcnow()
    session.flush()
    return row


def create_scrape_run(session: Session, provider: str, requested_count: int) -> ScrapeRun:
    run = ScrapeRun(provider=provider, requested_count=requested_count, status="running")
    session.add(run)
    session.flush()
    return run


def finish_scrape_run(
    session: Session,
    run_id: int,
    *,
    collected_count: int,
    failed_count: int,
    estimated_cost_usd: float,
    remote_monthly_usd: float | None,
    status: str,
    notes: str | None = None,
) -> None:
    run = session.get(ScrapeRun, run_id)
    if run:
        run.finished_at = utcnow()
        run.collected_count = collected_count
        run.failed_count = failed_count
        run.estimated_cost_usd = estimated_cost_usd
        run.remote_monthly_usd = remote_monthly_usd
        run.status = status
        run.notes = notes
        session.flush()


def _profile_statement(
    *,
    query: str | None = None,
    company: str | None = None,
    role: str | None = None,
    location: str | None = None,
    skill: str | None = None,
    tag: str | None = None,
    with_relations: bool = True,
):
    """The one place that knows how to filter profiles, so search and count never drift."""
    stmt = select(Profile).distinct()
    if with_relations:
        stmt = stmt.options(
            selectinload(Profile.experiences),
            selectinload(Profile.educations),
            selectinload(Profile.profile_skills).selectinload(ProfileSkill.skill),
        )

    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(
                Profile.full_name.ilike(like),
                Profile.headline.ilike(like),
                Profile.about.ilike(like),
                Profile.current_company.ilike(like),
                Profile.current_role.ilike(like),
                Profile.public_id.ilike(like),
            )
        )
    if company:
        like = f"%{company}%"
        stmt = stmt.outerjoin(Experience).where(
            or_(Profile.current_company.ilike(like), Experience.company_name.ilike(like))
        )
    if role:
        like = f"%{role}%"
        stmt = stmt.outerjoin(Experience).where(
            or_(
                Profile.current_role.ilike(like),
                Profile.headline.ilike(like),
                Experience.title.ilike(like),
            )
        )
    if location:
        like = f"%{location}%"
        stmt = stmt.where(or_(Profile.location.ilike(like), Profile.country.ilike(like)))
    if skill:
        like = f"%{skill}%"
        stmt = stmt.join(ProfileSkill).join(Skill).where(Skill.name.ilike(like))
    if tag:
        stmt = stmt.where(Profile.tags.ilike(f"%{tag}%"))
    return stmt


def search_profiles(
    session: Session,
    *,
    query: str | None = None,
    company: str | None = None,
    role: str | None = None,
    location: str | None = None,
    skill: str | None = None,
    tag: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Profile]:
    """Filter stored profiles using relational indexes across profiles, experiences, and skills."""
    stmt = (
        _profile_statement(
            query=query, company=company, role=role, location=location, skill=skill, tag=tag
        )
        .order_by(Profile.last_updated_at.desc())
        .limit(limit)
        .offset(max(0, offset))
    )
    return list(session.scalars(stmt).all())


def count_profiles(
    session: Session,
    *,
    query: str | None = None,
    company: str | None = None,
    role: str | None = None,
    location: str | None = None,
    skill: str | None = None,
    tag: str | None = None,
) -> int:
    """How many profiles match, regardless of page size."""
    stmt = _profile_statement(
        query=query,
        company=company,
        role=role,
        location=location,
        skill=skill,
        tag=tag,
        with_relations=False,
    ).with_only_columns(Profile.id).order_by(None)
    return int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def get_stats(session: Session, provider: str = "apify") -> dict[str, Any]:
    """Return full database and queue health metrics."""
    queue_counts = dict(
        session.execute(
            select(ScrapeQueue.status, func.count(ScrapeQueue.id)).group_by(ScrapeQueue.status)
        ).all()
    )

    return {
        "profiles": int(session.scalar(select(func.count(Profile.id))) or 0),
        "experiences": int(session.scalar(select(func.count(Experience.id))) or 0),
        "educations": int(session.scalar(select(func.count(Education.id))) or 0),
        "skills": int(session.scalar(select(func.count(Skill.id))) or 0),
        "queue": {
            "pending": int(queue_counts.get("pending", 0)),
            "processing": int(queue_counts.get("processing", 0)),
            "done": int(queue_counts.get("done", 0)),
            "failed": int(queue_counts.get("failed", 0)),
        },
        "usage": {
            "provider": provider,
            "today_profiles": get_daily_profiles_used(session, provider),
            "month_profiles": get_monthly_profiles_used(session, provider),
        },
        "runs_total": int(session.scalar(select(func.count(ScrapeRun.id))) or 0),
    }


def _profile_to_flat_row(p: Profile) -> dict[str, Any]:
    skills_list = [ps.skill.name for ps in p.profile_skills if ps.skill]
    return {
        "id": p.id,
        "public_id": p.public_id,
        "linkedin_url": p.linkedin_url,
        "full_name": p.full_name or "",
        "headline": p.headline or "",
        "current_role": p.current_role or "",
        "current_company": p.current_company or "",
        "location": p.location or "",
        "country": p.country or "",
        "industry": p.industry or "",
        "email": p.email or "",
        "website": p.website or "",
        "connections_count": p.connections_count if p.connections_count is not None else "",
        "followers_count": p.followers_count if p.followers_count is not None else "",
        "skills": "; ".join(skills_list),
        "experiences_count": len(p.experiences),
        "educations_count": len(p.educations),
        "tags": p.tags or "",
        "source": p.source or "",
        "last_updated_at": p.last_updated_at.isoformat() if p.last_updated_at else "",
    }


def _profile_to_full_dict(p: Profile) -> dict[str, Any]:
    return {
        **_profile_to_flat_row(p),
        "about": p.about,
        "skills": [ps.skill.name for ps in p.profile_skills if ps.skill],
        "experiences": [
            {
                "company_name": e.company_name,
                "title": e.title,
                "location": e.location,
                "start_date": e.start_date,
                "end_date": e.end_date,
                "is_current": e.is_current,
                "description": e.description,
            }
            for e in p.experiences
        ],
        "educations": [
            {
                "school_name": ed.school_name,
                "degree": ed.degree,
                "field_of_study": ed.field_of_study,
                "start_year": ed.start_year,
                "end_year": ed.end_year,
            }
            for ed in p.educations
        ],
    }


def export_profiles(
    session: Session,
    output_path: Path | str,
    *,
    fmt: str | None = None,
    query: str | None = None,
    company: str | None = None,
    role: str | None = None,
    location: str | None = None,
    skill: str | None = None,
    tag: str | None = None,
    limit: int = 100_000,
) -> int:
    """Export filtered profiles to CSV, JSONL, or XLSX."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    chosen_fmt = (fmt or out.suffix.lstrip(".") or "csv").lower()

    profiles = search_profiles(
        session,
        query=query,
        company=company,
        role=role,
        location=location,
        skill=skill,
        tag=tag,
        limit=limit,
    )

    if chosen_fmt == "jsonl":
        with out.open("w", encoding="utf-8") as f:
            for p in profiles:
                f.write(json.dumps(_profile_to_full_dict(p), ensure_ascii=False) + "\n")
        return len(profiles)

    rows = [_profile_to_flat_row(p) for p in profiles]
    headers = list(rows[0].keys()) if rows else [
        "id", "public_id", "linkedin_url", "full_name", "headline", "current_role",
        "current_company", "location", "country", "industry", "email", "website",
        "connections_count", "followers_count", "skills", "experiences_count",
        "educations_count", "tags", "source", "last_updated_at",
    ]

    if chosen_fmt == "csv":
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)
        return len(profiles)

    if chosen_fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Profiles"
        ws.append(headers)
        for r in rows:
            ws.append([r[h] for h in headers])
        wb.save(out)
        return len(profiles)

    raise ValueError(f"Formato de exportacao nao suportado: {chosen_fmt!r} (use csv, jsonl ou xlsx)")


def create_campaign(
    session: Session,
    *,
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    tags: str | None = None,
    country_code: str = "br",
    max_pages: int = 5,
) -> SearchCampaign:
    kw = (keywords or "").strip()
    if not kw:
        raise ValueError("Informe a area, cargo ou palavra-chave para buscar perfis.")
    camp = SearchCampaign(
        keywords=kw,
        location=(location or "").strip() or None,
        extra_terms=(extra_terms or "").strip() or None,
        tags=(tags or "").strip() or None,
        country_code=(country_code or "br").strip().lower()[:8],
        max_pages=max(1, min(20, int(max_pages))),
        enabled=True,
    )
    session.add(camp)
    session.flush()
    return camp


def list_campaigns(session: Session) -> list[SearchCampaign]:
    return list(
        session.scalars(select(SearchCampaign).order_by(SearchCampaign.id.desc())).all()
    )


def get_next_active_campaign(session: Session) -> SearchCampaign | None:
    return session.scalar(
        select(SearchCampaign)
        .where(
            SearchCampaign.enabled.is_(True),
            SearchCampaign.pages_fetched < SearchCampaign.max_pages,
        )
        .order_by(SearchCampaign.last_run_at.asc().nullsfirst(), SearchCampaign.id.asc())
        .limit(1)
    )


def toggle_campaign(session: Session, campaign_id: int, enabled: bool) -> SearchCampaign | None:
    camp = session.get(SearchCampaign, campaign_id)
    if camp:
        camp.enabled = enabled
        session.flush()
    return camp


def delete_campaign(session: Session, campaign_id: int) -> bool:
    camp = session.get(SearchCampaign, campaign_id)
    if camp is None:
        return False
    session.delete(camp)
    session.flush()
    return True
