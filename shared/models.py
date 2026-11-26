"""Unified lead schema: companies (Maps), people (LinkedIn) and client access.

Companies and people stay separate tables: a business and a candidate are not
the same row, and one shape would give `name`, `about` and `status` two
different meanings.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shared.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(moment: datetime) -> datetime:
    """SQLite returns naive datetimes; compare everything as UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class Company(Base):
    """One Google Maps business listing."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # place_id / data_id / cid / name+address, in that order: what makes a lead unique.
    dedup_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    place_id: Mapped[str] = mapped_column(String(255), default="", index=True)
    name: Mapped[str] = mapped_column(String(500), index=True)
    category: Mapped[str] = mapped_column(String(255), default="")
    categories: Mapped[str] = mapped_column(Text, default="")  # JSON list
    address: Mapped[str] = mapped_column(Text, default="")
    phone: Mapped[str] = mapped_column(String(100), default="", index=True)
    emails: Mapped[str] = mapped_column(Text, default="", index=True)  # comma separated
    website: Mapped[str] = mapped_column(String(500), default="")
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    socials: Mapped[str] = mapped_column(Text, default="")  # JSON object of network -> url
    maps_url: Mapped[str] = mapped_column(String(1000), default="")
    job_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    search_query: Mapped[str] = mapped_column(String(500), default="")
    source: Mapped[str] = mapped_column(String(32), default="maps")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    def socials_dict(self) -> dict:
        return json.loads(self.socials) if self.socials else {}

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "address": self.address,
            "phone": self.phone,
            "emails": self.emails,
            "website": self.website,
            "rating": self.rating,
            "review_count": self.review_count,
            "socials": self.socials_dict(),
            "maps_url": self.maps_url,
            "search_query": self.search_query,
        }


class Tenant(Base):
    """A paying client. The dataset is shared; the tenant gates access and expiry."""

    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), default="active")  # active | blocked
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    users: Mapped[list["User"]] = relationship(back_populates="tenant", cascade="all, delete-orphan")
    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int | None] = mapped_column(ForeignKey("tenants.id"), nullable=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), default="client")  # admin | client
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    tenant: Mapped[Tenant | None] = relationship(back_populates="users")

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    plan: Mapped[str] = mapped_column(String(64), default="mensal")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)

    tenant: Mapped[Tenant] = relationship(back_populates="subscriptions")

    def active_at(self, moment: datetime | None = None) -> bool:
        moment = moment or utcnow()
        return aware(self.started_at) <= moment <= aware(self.expires_at)


class MapImport(Base):
    """A CSV already read, so re-running the importer skips it."""

    __tablename__ = "map_imports"
    __table_args__ = (UniqueConstraint("file_name", name="uq_map_import_file"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_name: Mapped[str] = mapped_column(String(255))
    job_id: Mapped[str] = mapped_column(String(64), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    rows_seen: Mapped[int] = mapped_column(Integer, default=0)
    rows_new: Mapped[int] = mapped_column(Integer, default=0)
    rows_updated: Mapped[int] = mapped_column(Integer, default=0)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
