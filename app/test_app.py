"""End-to-end check of the portal. Run: python -m app.test_app"""

from __future__ import annotations

import os
import tempfile
from datetime import timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="leads-app-"))
os.environ["LEADS_DATABASE_URL"] = f"sqlite:///{(TMP / 'test.db').as_posix()}"
os.environ["LEADS_INGEST_KEY"] = "test-ingest-key"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402
from shared.db import SessionLocal, init_db  # noqa: E402
from shared.models import Company, Subscription, Tenant, User, utcnow  # noqa: E402


def seed() -> tuple[int, int]:
    init_db()
    with SessionLocal() as session:
        admin = User(email="admin@test", password_hash=auth.hash_password("admin123"), role="admin")
        tenant = Tenant(name="Cliente Teste")
        session.add_all([admin, tenant])
        session.flush()
        session.add(User(tenant_id=tenant.id, email="cliente@test", password_hash=auth.hash_password("cliente123")))
        session.add(Subscription(tenant_id=tenant.id, started_at=utcnow(), expires_at=utcnow() + timedelta(days=30)))
        for index in range(2):
            session.add(
                Company(
                    dedup_key=f"place_id:P{index}",
                    place_id=f"P{index}",
                    name=f"Empresa {index}",
                    category="Dentista",
                    address="Rua A, 1",
                    phone="+55 11 1111-1111" if index else "",
                    emails="a@example.com" if index else "",
                )
            )
        session.commit()
        return admin.id, tenant.id


def seed_people() -> None:
    """The LinkedIn pipeline owns this table; here we create just the columns the portal reads."""
    with SessionLocal() as session:
        session.execute(
            text(
                "CREATE TABLE IF NOT EXISTS profiles (id INTEGER PRIMARY KEY, public_id TEXT, "
                "linkedin_url TEXT, full_name TEXT, headline TEXT, current_role TEXT, current_company TEXT, "
                "location TEXT, email TEXT, followers_count INTEGER, connections_count INTEGER)"
            )
        )
        session.execute(
            text(
                "INSERT INTO profiles (id, full_name, current_role, current_company, location, email, linkedin_url) "
                "VALUES (1, 'Ana Silva', 'Analista', 'Acme', 'Curitiba', 'ana@example.com', 'https://linkedin.com/in/ana')"
            )
        )
        session.commit()


def expire(tenant_id: int) -> None:
    with SessionLocal() as session:
        sub = session.query(Subscription).filter(Subscription.tenant_id == tenant_id).one()
        sub.expires_at = utcnow() - timedelta(days=1)
        session.commit()


def main() -> int:
    admin_id, tenant_id = seed()
    seed_people()

    client = TestClient(app)
    assert client.get("/api/companies").status_code == 401
    assert client.post("/api/login", json={"email": "admin@test", "password": "errada"}).status_code == 401

    assert client.post("/api/login", json={"email": "admin@test", "password": "admin123"}).status_code == 200
    me = client.get("/api/me").json()
    assert me["role"] == "admin" and me["totals"]["companies"] == 2, me
    assert me["totals"]["people"] == 1, me

    people = client.get("/api/people?company=Acme").json()
    assert people["available"] and people["total"] == 1, people
    assert people["items"][0]["name"] == "Ana Silva", people
    assert client.get("/api/people?has_email=true").json()["total"] == 1
    assert client.get("/api/people?q=Recrutador").json()["total"] == 0

    page = client.get("/api/companies?has_email=true").json()
    assert page["total"] == 1 and page["items"][0]["name"] == "Empresa 1", page
    assert client.get("/api/companies?has_phone=true").json()["total"] == 1

    # The admin creates a client the same way the panel does.
    created = client.post(
        "/api/admin/clients",
        json={"name": "Novo", "email": "novo@test", "password": "senha123", "days": 30},
    )
    assert created.status_code == 200, created.text
    assert client.post(
        "/api/admin/clients",
        json={"name": "Novo", "email": "novo@test", "password": "senha123", "days": 30},
    ).status_code == 409
    assert len(client.get("/api/admin/clients").json()["items"]) == 2

    # A client with an active plan logs in and exports.
    other = TestClient(app)
    assert other.post("/api/login", json={"email": "cliente@test", "password": "cliente123"}).status_code == 200
    assert other.get("/api/me").json()["active"] is True
    assert other.get("/api/companies/export.csv").status_code == 200
    assert other.get("/api/people/export.csv").status_code == 200
    assert other.get("/api/admin/clients").status_code == 403

    # Expired: still logs in, reads, but cannot export.
    expire(tenant_id)
    assert other.get("/api/me").json()["active"] is False
    assert other.get("/api/companies").status_code == 200
    blocked = other.get("/api/companies/export.csv")
    assert blocked.status_code == 403, blocked.text
    assert "expirada" in blocked.json()["detail"]
    assert other.get("/api/people/export.csv").status_code == 403

    # Extending brings it back.
    assert client.post(f"/api/admin/clients/{tenant_id}/extend", json={"days": 30}).status_code == 200
    assert other.get("/api/companies/export.csv").status_code == 200

    # Blocking a tenant kills access even inside the paid period.
    assert client.post(f"/api/admin/clients/{tenant_id}/status", json={"blocked": True}).status_code == 200
    assert other.get("/api/companies/export.csv").status_code == 403

    # Ingestão do Maps: chave obrigatória, upsert idempotente por dedup_key.
    payload = [{"dedup_key": "place_id:INGEST1", "name": "Padaria Ingest", "phone": "+55 41 1234"}]
    assert client.post("/api/ingest/companies", json=payload).status_code == 401
    assert client.post(
        "/api/ingest/companies", json=payload, headers={"x-api-key": "errada"}
    ).status_code == 401
    first = client.post(
        "/api/ingest/companies", json=payload, headers={"x-api-key": "test-ingest-key"}
    )
    assert first.status_code == 200 and first.json()["created"] == 1, first.text
    again = client.post(
        "/api/ingest/companies", json=payload, headers={"x-api-key": "test-ingest-key"}
    )
    assert again.json() == {"received": 1, "created": 0, "updated": 1, "skipped": 0}, again.text
    assert client.post(
        "/api/ingest/companies",
        json=[{"name": "sem chave"}],
        headers={"x-api-key": "test-ingest-key"},
    ).json()["skipped"] == 1

    print("ok portal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
