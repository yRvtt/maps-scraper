"""The portal: one login, one place to read the leads you collected.

Run: python -m app.main            (http://127.0.0.1:8090)
     python -m app.main create-admin <email> <senha>
     python -m app.main import-maps
"""

from __future__ import annotations

import argparse
import csv
import hmac
import os
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app import auth
from shared import import_maps
from shared.db import APP_WEB_DIR, SessionLocal, init_db
from shared.models import Company, Subscription, Tenant, User, aware, utcnow

app = FastAPI(title="Leads Hub", docs_url=None, redoc_url=None)
LINKEDIN_URL = os.getenv("LINKEDIN_URL", "http://127.0.0.1:8091").rstrip("/")


def get_session():
    with SessionLocal() as session:
        yield session


def current_user(request: Request, session: Session = Depends(get_session)) -> User:
    user_id = auth.read_cookie(request.cookies.get(auth.SESSION_COOKIE))
    user = session.get(User, user_id) if user_id else None
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Faça login para continuar.")
    return user


def current_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Apenas o administrador.")
    return user


def access(session: Session, user: User) -> dict:
    """Admins never expire; clients need an active tenant and a subscription in date."""
    if user.is_admin:
        return {"active": True, "expires_at": None, "tenant": None}
    tenant = session.get(Tenant, user.tenant_id) if user.tenant_id else None
    if tenant is None or tenant.status != "active":
        return {"active": False, "expires_at": None, "tenant": tenant}
    row = session.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant.id)
        .order_by(Subscription.expires_at.desc())
    ).scalars().first()
    if row is None or not row.active_at():
        return {"active": False, "expires_at": row.expires_at if row else None, "tenant": tenant}
    return {"active": True, "expires_at": row.expires_at, "tenant": tenant}


@app.post("/api/login")
def login(payload: dict, request: Request, session: Session = Depends(get_session)):
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""
    user = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user is None or not user.is_active or not auth.verify_password(password, user.password_hash):
        agent = (request.headers.get("user-agent") or "")[:70]
        print(f"[login-falhou] email={email!r} ua={agent!r}", flush=True)
        raise HTTPException(status_code=401, detail="E-mail ou senha inválidos.")
    response = JSONResponse({"ok": True})
    response.set_cookie(auth.SESSION_COOKIE, auth.make_cookie(user.id), **auth.cookie_settings())
    return response


@app.get("/auth/enter")
def enter_with_link(k: str = "", session: Session = Depends(get_session)):
    """Magic link: logs the admin in without typing the password. Valid for one day."""
    if not auth.enter_valid(k):
        raise HTTPException(status_code=403, detail="Link inválido ou expirado. Gere outro.")
    user = session.execute(
        select(User).where(User.role == "admin").order_by(User.id)
    ).scalars().first()
    if user is None:
        raise HTTPException(status_code=403, detail="Nenhum administrador cadastrado.")
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(auth.SESSION_COOKIE, auth.make_cookie(user.id), **auth.cookie_settings())
    return response


ENGINE_BASE = "http://127.0.0.1:8080"


def engine(path: str, method: str = "GET", payload: dict | None = None, timeout: int = 20):
    """Talk to the Maps engine on localhost. The engine checks the Host header."""
    request = urllib.request.Request(
        ENGINE_BASE + path,
        method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json", "Host": "localhost"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    return json.loads(body) if body else None


@app.get("/api/collect/maps/jobs")
def collect_jobs(admin: User = Depends(current_admin)):
    try:
        jobs = engine("/api/v1/jobs") or []
    except Exception as error:  # engine parado ou porta diferente
        return {"engine": False, "error": str(error), "jobs": []}
    items = [
        {
            "id": job.get("ID"),
            "name": job.get("Name"),
            "status": job.get("Status"),
            "date": job.get("Date"),
            "places": (job.get("Progress") or {}).get("places") or 0,
            "error": job.get("Error") or "",
        }
        for job in jobs
    ]
    return {"engine": True, "jobs": items}


@app.get("/api/collect/maps/cities")
def collect_cities(q: str = "", admin: User = Depends(current_admin)):
    try:
        return engine("/api/v1/cities?q=" + urllib.parse.quote(q)) or []
    except Exception:
        return []


@app.post("/api/collect/maps/jobs")
def collect_create(payload: dict, admin: User = Depends(current_admin)):
    what = (payload.get("what") or "").strip()
    where = (payload.get("where") or "").strip()
    depth = max(1, min(int(payload.get("depth") or 5), 20))
    if not what or not where:
        raise HTTPException(status_code=422, detail="Informe o tipo de negócio e a cidade.")
    body = {
        "name": f"{what} - {where}"[:200],
        "keywords": [f"{what} in {where}"],
        "lang": "pt",
        "max_time": int(payload.get("max_time") or 600),
        "depth": depth,
        "email": True,
        "socials": True,
    }
    try:
        cities = engine("/api/v1/cities?q=" + urllib.parse.quote(where)) or []
        if cities:
            body["lat"] = str(cities[0]["lat"])
            body["lon"] = str(cities[0]["lon"])
            body["country"] = (cities[0].get("country") or "br").lower()
        created = engine("/api/v1/jobs", "POST", body)
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Motor do Maps indisponível: {error}")
    return {"id": created.get("id") if created else None}


@app.post("/api/logout")
def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.SESSION_COOKIE)
    return response


@app.get("/api/me")
def me(user: User = Depends(current_user), session: Session = Depends(get_session)):
    state = access(session, user)
    return {
        "email": user.email,
        "role": user.role,
        "tenant": state["tenant"].name if state["tenant"] else None,
        "active": state["active"],
        "expires_at": state["expires_at"].date().isoformat() if state["expires_at"] else None,
        "totals": {
            "companies": session.scalar(select(func.count()).select_from(Company)) or 0,
            "people": (
                session.execute(text("SELECT count(*) FROM profiles")).scalar() or 0
                if people_available(session)
                else 0
            ),
        },
    }


def company_filters(query, q: str, category: str, has_email: bool, has_phone: bool):
    if q:
        like = f"%{q}%"
        query = query.where(
            or_(
                Company.name.ilike(like),
                Company.address.ilike(like),
                Company.category.ilike(like),
                Company.website.ilike(like),
            )
        )
    if category:
        query = query.where(Company.category.ilike(f"%{category}%"))
    if has_email:
        query = query.where(Company.emails != "")
    if has_phone:
        query = query.where(Company.phone != "")
    return query


@app.get("/api/companies")
def list_companies(
    q: str = "",
    category: str = "",
    has_email: bool = False,
    has_phone: bool = False,
    limit: int = 50,
    offset: int = 0,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    limit = max(1, min(limit, 200))
    query = company_filters(select(Company), q, category, has_email, has_phone)
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.execute(
        query.order_by(Company.name).offset(max(0, offset)).limit(limit)
    ).scalars().all()
    return {"total": total, "offset": offset, "items": [row.as_dict() for row in rows]}


@app.get("/api/companies/export.csv")
def export_companies(
    q: str = "",
    category: str = "",
    has_email: bool = False,
    has_phone: bool = False,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    state = access(session, user)
    if not state["active"]:
        raise HTTPException(status_code=403, detail="Assinatura expirada. Renove para exportar.")
    query = company_filters(select(Company), q, category, has_email, has_phone)
    rows = session.execute(query.order_by(Company.name)).scalars().all()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["nome", "categoria", "endereco", "telefone", "emails", "site", "nota", "avaliacoes", "instagram", "facebook", "linkedin", "maps_url"]
    )
    for row in rows:
        socials = row.socials_dict()
        writer.writerow(
            [
                row.name, row.category, row.address, row.phone, row.emails, row.website,
                row.rating, row.review_count,
                socials.get("instagram", ""), socials.get("facebook", ""), socials.get("linkedin", ""),
                row.maps_url,
            ]
        )
    filename = f"empresas-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/admin/clients")
def list_clients(admin: User = Depends(current_admin), session: Session = Depends(get_session)):
    tenants = session.execute(select(Tenant).order_by(Tenant.name)).scalars().all()
    items = []
    for tenant in tenants:
        sub = session.execute(
            select(Subscription)
            .where(Subscription.tenant_id == tenant.id)
            .order_by(Subscription.expires_at.desc())
        ).scalars().first()
        items.append(
            {
                "id": tenant.id,
                "name": tenant.name,
                "status": tenant.status,
                "emails": [user.email for user in tenant.users],
                "expires_at": sub.expires_at.date().isoformat() if sub else None,
                "active": bool(sub and sub.active_at() and tenant.status == "active"),
            }
        )
    return {"items": items}


@app.post("/api/admin/clients")
def create_client(payload: dict, admin: User = Depends(current_admin), session: Session = Depends(get_session)):
    name = (payload.get("name") or "").strip()
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""
    days = int(payload.get("days") or 30)
    if not name or not email or len(password) < 6:
        raise HTTPException(status_code=422, detail="Nome, e-mail e senha (6+ caracteres) são obrigatórios.")
    if session.execute(select(User).where(User.email == email)).scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Já existe um usuário com esse e-mail.")
    tenant = Tenant(name=name)
    session.add(tenant)
    session.flush()
    session.add(User(tenant_id=tenant.id, email=email, password_hash=auth.hash_password(password), role="client"))
    session.add(Subscription(tenant_id=tenant.id, started_at=utcnow(), expires_at=utcnow() + timedelta(days=days)))
    session.commit()
    return {"id": tenant.id}


@app.post("/api/admin/clients/{tenant_id}/extend")
def extend_client(tenant_id: int, payload: dict, admin: User = Depends(current_admin), session: Session = Depends(get_session)):
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Cliente não encontrado.")
    days = int(payload.get("days") or 30)
    now = utcnow()
    sub = session.execute(
        select(Subscription).where(Subscription.tenant_id == tenant_id).order_by(Subscription.expires_at.desc())
    ).scalars().first()
    base = sub.expires_at if sub and aware(sub.expires_at) > now else now
    session.add(Subscription(tenant_id=tenant_id, started_at=now, expires_at=base + timedelta(days=days)))
    session.commit()
    return {"ok": True}


@app.post("/api/admin/clients/{tenant_id}/status")
def set_client_status(tenant_id: int, payload: dict, admin: User = Depends(current_admin), session: Session = Depends(get_session)):
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Cliente não encontrado.")
    tenant.status = "blocked" if payload.get("blocked") else "active"
    session.commit()
    return {"ok": True}


@app.post("/api/admin/import-maps")
def import_maps_now(admin: User = Depends(current_admin), session: Session = Depends(get_session)):
    return import_maps.run(session)


PEOPLE_COLUMNS = (
    "p.id, p.full_name, p.headline, p.current_role, p.current_company, p.location, "
    "p.email, p.linkedin_url, p.followers_count, p.connections_count"
)


def people_available(session: Session) -> bool:
    return (
        session.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='profiles'")
        ).scalar()
        is not None
    )


def people_where(q: str, company: str, location: str, has_email: bool, skill: str = "") -> tuple[str, dict]:
    clauses: list[str] = []
    params: dict = {}
    if q:
        clauses.append(
            "(p.full_name LIKE :like OR p.headline LIKE :like OR p.current_company LIKE :like "
            "OR p.current_role LIKE :like OR p.location LIKE :like)"
        )
        params["like"] = f"%{q}%"
    if company:
        clauses.append("p.current_company LIKE :company")
        params["company"] = f"%{company}%"
    if location:
        clauses.append("p.location LIKE :location")
        params["location"] = f"%{location}%"
    if skill:
        clauses.append(
            "EXISTS (SELECT 1 FROM profile_skills ps JOIN skills s ON s.id = ps.skill_id "
            "WHERE ps.profile_id = p.id AND s.name LIKE :skill)"
        )
        params["skill"] = f"%{skill}%"
    if has_email:
        clauses.append("p.email IS NOT NULL AND p.email != ''")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


@app.get("/api/people")
def list_people(
    q: str = "",
    company: str = "",
    location: str = "",
    has_email: bool = False,
    skill: str = "",
    limit: int = 50,
    offset: int = 0,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    limit = max(1, min(limit, 200))
    if not people_available(session):
        return {"total": 0, "offset": 0, "items": [], "available": False}
    where, params = people_where(q, company, location, has_email, skill)
    total = session.execute(text("SELECT count(*) FROM profiles p" + where), params).scalar() or 0
    rows = session.execute(
        text(
            f"SELECT {PEOPLE_COLUMNS} FROM profiles p{where} "
            "ORDER BY p.full_name LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": max(0, offset)},
    ).mappings().all()
    items = [
        {
            "id": row["id"],
            "name": row["full_name"],
            "headline": row["headline"],
            "role": row["current_role"],
            "company": row["current_company"],
            "location": row["location"],
            "email": row["email"],
            "url": row["linkedin_url"],
            "followers": row["followers_count"],
        }
        for row in rows
    ]
    return {"total": total, "offset": offset, "items": items, "available": True}


@app.get("/api/people/export.csv")
def export_people(
    q: str = "",
    company: str = "",
    location: str = "",
    has_email: bool = False,
    skill: str = "",
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    state = access(session, user)
    if not state["active"]:
        raise HTTPException(status_code=403, detail="Assinatura expirada. Renove para exportar.")
    where, params = people_where(q, company, location, has_email, skill)
    rows = (
        session.execute(text(f"SELECT {PEOPLE_COLUMNS} FROM profiles p{where} ORDER BY p.full_name"), params)
        .mappings()
        .all()
        if people_available(session)
        else []
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["nome", "cargo", "empresa", "local", "email", "headline", "seguidores", "linkedin_url"])
    for row in rows:
        writer.writerow(
            [
                row["full_name"], row["current_role"], row["current_company"], row["location"],
                row["email"], row["headline"], row["followers_count"], row["linkedin_url"],
            ]
        )
    filename = f"pessoas-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _xlsx_bytes(sheet: str, headers: list[str], rows: list[list], widths: list[int], number_cols: tuple[int, ...] = ()) -> bytes:
    """The layout the owner approved: Arial 10, blue header, frozen row, autofilter."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    for index, title in enumerate(headers, start=1):
        cell = worksheet.cell(row=1, column=index, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="top")
        worksheet.column_dimensions[get_column_letter(index)].width = widths[index - 1]
    for row_index, row in enumerate(rows, start=2):
        for col_index, value in enumerate(row, start=1):
            cell = worksheet.cell(row=row_index, column=col_index, value=value)
            cell.font = Font(name="Arial", size=10)
            if col_index in number_cols:
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="top")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="top")
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows) + 1}"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _xlsx_download(sheet: str, headers: list[str], rows: list[list], widths: list[int], number_cols: tuple[int, ...] = ()) -> StreamingResponse:
    filename = f"{sheet}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}.xlsx"
    return StreamingResponse(
        iter([_xlsx_bytes(sheet, headers, rows, widths, number_cols)]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


PEOPLE_HEADERS = ["nome", "cargo", "empresa", "local", "email", "headline", "seguidores", "linkedin_url"]
PEOPLE_WIDTHS = [28, 30, 32, 34, 24, 60, 12, 55]

COMPANY_HEADERS = [
    "nome", "categoria", "endereco", "telefone", "emails", "site",
    "nota", "avaliacoes", "instagram", "facebook", "linkedin", "maps_url",
]
COMPANY_WIDTHS = [30, 22, 40, 18, 28, 30, 8, 12, 30, 30, 30, 55]


@app.get("/api/people/export.xlsx")
def export_people_xlsx(
    q: str = "",
    company: str = "",
    location: str = "",
    has_email: bool = False,
    skill: str = "",
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    state = access(session, user)
    if not state["active"]:
        raise HTTPException(status_code=403, detail="Assinatura expirada. Renove para exportar.")
    where, params = people_where(q, company, location, has_email, skill)
    rows = (
        session.execute(text(f"SELECT {PEOPLE_COLUMNS} FROM profiles p{where} ORDER BY p.full_name"), params)
        .mappings()
        .all()
        if people_available(session)
        else []
    )
    data = [
        [
            row["full_name"], row["current_role"], row["current_company"], row["location"],
            row["email"], row["headline"], row["followers_count"], row["linkedin_url"],
        ]
        for row in rows
    ]
    return _xlsx_download("pessoas", PEOPLE_HEADERS, data, PEOPLE_WIDTHS, number_cols=(7,))


@app.get("/api/companies/export.xlsx")
def export_companies_xlsx(
    q: str = "",
    category: str = "",
    has_email: bool = False,
    has_phone: bool = False,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    state = access(session, user)
    if not state["active"]:
        raise HTTPException(status_code=403, detail="Assinatura expirada. Renove para exportar.")
    query = company_filters(select(Company), q, category, has_email, has_phone)
    rows = session.execute(query.order_by(Company.name)).scalars().all()
    data = []
    for row in rows:
        socials = row.socials_dict()
        data.append(
            [
                row.name, row.category, row.address, row.phone, row.emails, row.website,
                row.rating, row.review_count,
                socials.get("instagram", ""), socials.get("facebook", ""), socials.get("linkedin", ""),
                row.maps_url,
            ]
        )
    return _xlsx_download("empresas", COMPANY_HEADERS, data, COMPANY_WIDTHS, number_cols=(8,))


INGEST_FIELDS = (
    "place_id", "name", "category", "categories", "address", "phone", "emails",
    "website", "rating", "review_count", "lat", "lon", "socials", "maps_url",
    "job_id", "search_query", "source",
)


@app.post("/api/ingest/companies")
def ingest_companies(payload: list[dict], request: Request, session: Session = Depends(get_session)):
    """Recebida a coleta do Maps (máquina local) e grava no banco da VPS. Idempotente por dedup_key."""
    expected = os.environ.get("LEADS_INGEST_KEY", "")
    received = request.headers.get("x-api-key", "")
    if not expected or not hmac.compare_digest(received, expected):
        raise HTTPException(status_code=401, detail="Chave de ingestão inválida.")
    created = updated = skipped = 0
    for item in payload:
        key = (item.get("dedup_key") or "").strip()
        if not key or not (item.get("name") or "").strip():
            skipped += 1
            continue
        company = session.execute(
            select(Company).where(Company.dedup_key == key)
        ).scalar_one_or_none()
        if company is None:
            company = Company(dedup_key=key)
            session.add(company)
            created += 1
        else:
            updated += 1
        for field in INGEST_FIELDS:
            if field in item and item[field] is not None:
                setattr(company, field, item[field])
    session.commit()
    print(f"[ingest] recebidos={len(payload)} novos={created} atualizados={updated} ignorados={skipped}", flush=True)
    return {"received": len(payload), "created": created, "updated": updated, "skipped": skipped}


@app.get("/")
def index():
    return FileResponse(APP_WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})


_proxy_client: httpx.AsyncClient | None = None


def _get_proxy_client() -> httpx.AsyncClient:
    global _proxy_client
    if _proxy_client is None or _proxy_client.is_closed:
        _proxy_client = httpx.AsyncClient(timeout=300.0)
    return _proxy_client


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def linkedin_proxy(path: str, request: Request, admin: User = Depends(current_admin)):
    """Everything under /api that the portal does not own goes to the LinkedIn panel (8091)."""
    url = LINKEDIN_URL + "/api/" + path
    if request.url.query:
        url += "?" + request.url.query
    body = await request.body()
    try:
        response = await _get_proxy_client().request(
            request.method,
            url,
            content=body or None,
            headers={
                "Content-Type": request.headers.get("content-type", "application/json"),
                "Host": "localhost",
            },
        )
    except Exception as error:
        raise HTTPException(status_code=503, detail=f"Painel do LinkedIn indisponível: {error}")
    media = response.headers.get("content-type", "application/json")
    disposition = response.headers.get("content-disposition")
    extra = {"content-disposition": disposition} if disposition else {}
    return Response(content=response.content, status_code=response.status_code, media_type=media, headers=extra)


app.mount("/static", StaticFiles(directory=APP_WEB_DIR), name="static")


def _first_run(session: Session) -> None:
    if session.scalar(select(func.count()).select_from(User)):
        return
    email = "admin@local"
    password = auth.random_password()
    session.add(User(email=email, password_hash=auth.hash_password(password), role="admin"))
    session.commit()
    print(f"[admin criado] email={email} senha={password}  (troque com: python -m app.main passwd <senha>)")


def create_admin(email: str, password: str) -> None:
    init_db()
    with SessionLocal() as session:
        existing = session.execute(select(User).where(User.email == email.lower())).scalar_one_or_none()
        if existing:
            existing.password_hash = auth.hash_password(password)
            existing.role = "admin"
        else:
            session.add(User(email=email.lower(), password_hash=auth.hash_password(password), role="admin"))
        session.commit()
    print(f"admin ok: {email}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Portal de leads")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "create-admin", "import-maps", "login-link"])
    parser.add_argument("args", nargs="*")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parsed = parser.parse_args()

    if parsed.command == "create-admin":
        if len(parsed.args) != 2:
            parser.error("use: create-admin <email> <senha>")
        create_admin(*parsed.args)
        return 0
    if parsed.command == "import-maps":
        init_db()
        with SessionLocal() as session:
            print(import_maps.run(session))
        return 0
    if parsed.command == "login-link":
        init_db()
        token = auth.enter_token()
        print(f"PC:    http://127.0.0.1:{parsed.port}/auth/enter?k={token}")
        print(f"QR:    qualquer host do portal + /auth/enter?k={token}")
        print("vale ate a meia-noite de hoje")
        return 0

    import uvicorn

    init_db()
    with SessionLocal() as session:
        _first_run(session)
    uvicorn.run(app, host=parsed.host, port=parsed.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
