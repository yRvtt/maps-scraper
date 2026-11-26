"""FastAPI backend for the LinkedIn Profile Pipeline Web CRM UI (Light Mode)."""

from __future__ import annotations

import json
import logging
import tempfile
import threading
from collections import deque
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import desc, select, update
from sqlalchemy.orm import selectinload

from .config import PROJECT_ROOT, Settings, load_settings
from .database import Database
from .discovery import run_campaign_discovery
from .importer import import_profiles_from_file, import_urls_from_file
from .models import Profile, ProfileSkill, ScrapeQueue, ScrapeRun, SearchCampaign
from .providers import (
    AccountProfileProvider,
    MultiApiPoolProvider,
    ProviderError,
    QuotaExceededError,
    get_provider_daily_limit,
    interactive_account_login,
)
from .repository import (
    count_profiles,
    create_campaign,
    delete_campaign,
    enqueue_urls,
    export_profiles,
    get_daily_profiles_used,
    get_monthly_profiles_used,
    get_stats,
    list_campaigns,
    search_profiles,
    toggle_campaign,
)
from .worker import PipelineWorker, build_provider

WEB_DIR = PROJECT_ROOT / "web"
ENV_FILE = PROJECT_ROOT / ".env"


class MemoryLogHandler(logging.Handler):
    """Thread-safe ring buffer capturing pipeline/worker logs for the live UI console."""

    def __init__(self, maxlen: int = 250) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        with self._lock:
            self._seq += 1
            self._entries.append(
                {
                    "id": self._seq,
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": msg,
                }
            )

    def add_manual(self, level: str, message: str) -> None:
        with self._lock:
            self._seq += 1
            self._entries.append(
                {
                    "id": self._seq,
                    "timestamp": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                    "level": level.upper(),
                    "logger": "ui",
                    "message": message,
                }
            )

    def get_since(self, since_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [e for e in self._entries if e["id"] > since_id]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class WebWorkerManager:
    """Controls the 24/7 worker lifecycle from the Web UI safely across threads."""

    def __init__(self, db: Database, log_buffer: MemoryLogHandler) -> None:
        self.db = db
        self.log_buffer = log_buffer
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._worker: PipelineWorker | None = None
        self._active_provider: str | None = None
        self._state: str = "stopped"  # stopped | running | stopping | running_once
        self._last_message: str = "Worker pronto (parado)."
        self._started_at: str | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._thread is not None and self._thread.is_alive()
            if not alive and self._state in ("running", "stopping", "running_once"):
                self._state = "stopped"
            return {
                "state": self._state,
                "running": alive,
                "provider": self._active_provider,
                "started_at": self._started_at,
                "last_message": self._last_message,
            }

    def start(self, settings: Settings, provider_name: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise HTTPException(status_code=409, detail="Worker ja esta em execucao.")

            provider = build_provider(settings, override_name=provider_name, db=self.db)
            worker = PipelineWorker(self.db, provider, settings)
            self._worker = worker
            self._active_provider = provider.name
            self._state = "running"
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._last_message = f"Worker 24/7 ativo ({provider.name})."

            def _loop() -> None:
                self.log_buffer.add_manual(
                    "INFO",
                    f"Worker 24/7 iniciado (provedor={provider.name}, lote={settings.batch_size}, sem limite diario — puxando tudo da cota gratis).",
                )
                try:
                    was_idle = False
                    while not worker._stop_requested:
                        res = worker.run_once()
                        with self._lock:
                            self._last_message = f"[{res.status}] {res.message}"
                        if res.status == "idle":
                            if not was_idle:
                                self.log_buffer.add_manual(
                                    "WARNING",
                                    "Fila vazia e sem mais páginas nos alvos ativos. Cadastre novos alvos para continuar coletando.",
                                )
                                was_idle = True
                        else:
                            was_idle = False
                        if worker._stop_requested:
                            break
                        if res.status == "quota_paused":
                            sleep_s = settings.quota_pause_seconds
                        elif res.status == "completed":
                            sleep_s = 3
                        else:
                            sleep_s = settings.poll_interval_seconds
                        worker._sleep_interruptible(sleep_s)
                except Exception as exc:
                    self.log_buffer.add_manual("ERROR", f"Erro inesperado no worker: {exc}")
                    with self._lock:
                        self._last_message = f"Erro: {exc}"
                finally:
                    if hasattr(provider, "close"):
                        provider.close()
                    with self._lock:
                        self._state = "stopped"
                        self._worker = None
                    self.log_buffer.add_manual("INFO", "Worker 24/7 pausado com seguranca.")

            t = threading.Thread(target=_loop, name="linkedin-worker-24x7", daemon=True)
            self._thread = t
            t.start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._worker is None or self._thread is None or not self._thread.is_alive():
                self._state = "stopped"
                self._last_message = "Worker parado."
                return self.status()
            self._state = "stopping"
            self._last_message = "Pausando worker apos o ciclo atual..."
            self._worker.request_stop()
            self.log_buffer.add_manual("INFO", "Solicitacao de pausa enviada ao Worker 24/7.")
            return self.status()

    def wake(self) -> None:
        with self._lock:
            if self._worker is not None:
                self._worker.wake_up()

    def run_once(self, settings: Settings, provider_name: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise HTTPException(
                    status_code=409,
                    detail="Pause o Worker 24/7 antes de rodar um lote manual.",
                )
            self._state = "running_once"
            self._active_provider = (provider_name or settings.provider).lower()

        provider = build_provider(settings, override_name=provider_name, db=self.db)
        worker = PipelineWorker(self.db, provider, settings)
        try:
            self.log_buffer.add_manual("INFO", f"Executando lote unico ({provider.name})...")
            res = worker.run_once()
            with self._lock:
                self._last_message = f"[{res.status}] {res.message}"
                self._state = "stopped"
            return asdict(res)
        finally:
            if hasattr(provider, "close"):
                provider.close()
            with self._lock:
                if self._state == "running_once":
                    self._state = "stopped"


class EnqueueRequest(BaseModel):
    urls: list[str]
    tags: str | None = None
    priority: int = 100
    force: bool = False


class WorkerActionRequest(BaseModel):
    provider: str | None = None


class AccountCookieRequest(BaseModel):
    li_at: str = ""
    jsessionid: str = ""


logger = logging.getLogger(__name__)


class CampaignCreateRequest(BaseModel):
    keywords: str
    location: str | None = None
    extra_terms: str | None = None
    tags: str | None = None
    country_code: str = "global"
    max_pages: int = 5
    discover_now: bool = True
    provider: str | None = None


class CampaignDiscoverRequest(BaseModel):
    provider: str | None = None
    pages: int = 1


class CampaignToggleRequest(BaseModel):
    enabled: bool


class SettingsUpdateRequest(BaseModel):
    provider: str | None = None
    apify_api_token: str | None = None
    apify_actor_id: str | None = None
    apify_input_mode: str | None = None
    brightdata_api_key: str | None = None
    brightdata_max_per_day: int | None = None
    pdl_api_key: str | None = None
    pdl_max_per_day: int | None = None
    scrapecreators_api_key: str | None = None
    enrichlayer_api_key: str | None = None
    serper_api_key: str | None = None
    tavily_api_key: str | None = None
    serpapi_api_key: str | None = None
    free_tier_max_monthly_usd: float | None = None
    max_profiles_per_day: int | None = None
    max_profiles_per_month: int | None = None
    batch_size: int | None = None
    account_max_profiles_per_day: int | None = None
    account_delay_seconds: int | None = None
    account_headless: bool | None = None


def _update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    elif (PROJECT_ROOT / ".env.example").exists():
        lines = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 10:
        return "*" * len(token)
    return f"{token[:6]}...{token[-4:]}"


def create_app(env_file: Path | str | None = None, db_override: Database | None = None) -> FastAPI:
    """Create and wire the FastAPI application."""
    target_env = Path(env_file) if env_file else ENV_FILE
    settings_ref: dict[str, Settings] = {"current": load_settings(target_env)}

    db = db_override or Database(settings_ref["current"].resolved_database_url())
    db.create_tables()

    log_buffer = MemoryLogHandler(maxlen=250)
    log_buffer.setFormatter(logging.Formatter("%(message)s"))

    for logger_name in (
        "src.worker",
        "src.discovery",
        "src.providers.apify_provider",
        "src.providers.account_provider",
        "src.providers.extra_providers",
        "src.providers.pool_provider",
        "src.repository",
    ):
        lg = logging.getLogger(logger_name)
        lg.setLevel(logging.INFO)
        if not any(isinstance(h, MemoryLogHandler) for h in lg.handlers):
            lg.addHandler(log_buffer)

    manager = WebWorkerManager(db, log_buffer)
    login_state: dict[str, Any] = {"in_progress": False, "last_message": ""}
    log_buffer.add_manual("INFO", "Painel Web inicializado (Modelos: API Apify Free Tier + Conta Playwright).")

    app = FastAPI(title="LinkedIn Profile CRM & Pipeline", version="1.0.0")

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    def _current_settings() -> Settings:
        return settings_ref["current"]

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = WEB_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="web/index.html nao encontrado.")
        return HTMLResponse(
            index_path.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.get("/api/overview")
    def api_overview(provider: str | None = None) -> dict[str, Any]:
        st_cfg = _current_settings()
        prov = (provider or st_cfg.provider).lower()
        with db.session() as session:
            stats = get_stats(session, provider=prov)
            runs = session.scalars(
                select(ScrapeRun).order_by(desc(ScrapeRun.id)).limit(8)
            ).all()
            recent_runs = [
                {
                    "id": r.id,
                    "provider": r.provider,
                    "status": r.status,
                    "requested": r.requested_count,
                    "collected": r.collected_count,
                    "failed": r.failed_count,
                    "cost_usd": round(r.estimated_cost_usd or 0.0, 4),
                    "started_at": r.started_at.isoformat() if r.started_at else None,
                    "notes": r.notes,
                }
                for r in runs
            ]

        account_prov = AccountProfileProvider(st_cfg)
        pool_prov = MultiApiPoolProvider(st_cfg, db=db)
        pool_names = pool_prov.active_provider_names()
        pool_prov.close()

        search_apis = [
            name
            for name, ok in (
                ("serper", bool(st_cfg.serper_api_key.strip())),
                ("tavily", bool(st_cfg.tavily_api_key.strip())),
                ("serpapi", bool(st_cfg.serpapi_api_key.strip())),
                ("apify", bool(st_cfg.apify_api_token.strip())),
            )
            if ok
        ]

        if prov == "auto":
            caps = [get_provider_daily_limit(st_cfg, p) for p in pool_names]
            daily_limit = sum(caps) if caps and all(c > 0 for c in caps) else 0
            with db.session() as session:
                today_pool_used = sum(get_daily_profiles_used(session, p) for p in pool_names)
            stats["usage"]["today_profiles"] = today_pool_used
        else:
            daily_limit = get_provider_daily_limit(st_cfg, prov)

        with db.session() as session:
            campaigns = list_campaigns(session)
            active_campaigns = sum(
                1 for c in campaigns if c.enabled and c.pages_fetched < c.max_pages
            )

        return {
            "stats": stats,
            "limits": {
                "max_profiles_per_day": daily_limit,
                "apify_max_profiles_per_day": st_cfg.max_profiles_per_day,
                "account_max_profiles_per_day": st_cfg.account_max_profiles_per_day,
                "account_delay_seconds": st_cfg.account_delay_seconds,
                "max_profiles_per_month": st_cfg.max_profiles_per_month,
                "free_tier_max_monthly_usd": st_cfg.free_tier_max_monthly_usd,
                "batch_size": st_cfg.batch_size,
                "provider_default": st_cfg.provider,
                "apify_configured": bool(st_cfg.apify_api_token),
                "account_connected": account_prov.has_session(),
                "account_login_in_progress": bool(login_state["in_progress"]),
                "active_campaigns": active_campaigns,
                "pool_providers": pool_names,
                "search_providers": search_apis,
            },
            "worker": manager.status(),
            "recent_runs": recent_runs,
        }

    @app.get("/api/quota")
    def api_quota(provider: str | None = None) -> dict[str, Any]:
        st_cfg = _current_settings()
        prov_name = (provider or st_cfg.provider).lower()
        with db.session() as session:
            daily_used = get_daily_profiles_used(session, prov_name)
            monthly_used = get_monthly_profiles_used(session, prov_name)

        prov = build_provider(st_cfg, override_name=prov_name, db=db)
        try:
            remote = prov.check_quota()
            remote_dict = asdict(remote)
        except ProviderError as exc:
            remote_dict = {
                "provider": prov_name,
                "can_spend": False,
                "monthly_used_usd": None,
                "monthly_limit_usd": None,
                "effective_cap_usd": st_cfg.free_tier_max_monthly_usd,
                "reason": str(exc),
            }
        finally:
            if hasattr(prov, "close"):
                prov.close()

        return {
            "provider": prov_name,
            "daily_used": daily_used,
            "daily_limit": get_provider_daily_limit(st_cfg, prov_name),
            "monthly_used": monthly_used,
            "monthly_limit": st_cfg.max_profiles_per_month,
            "remote": remote_dict,
        }

    @app.get("/api/profiles")
    def api_profiles(
        q: str | None = None,
        company: str | None = None,
        role: str | None = None,
        location: str | None = None,
        skill: str | None = None,
        tag: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        with db.session() as session:
            profiles = search_profiles(
                session,
                query=q or None,
                company=company or None,
                role=role or None,
                location=location or None,
                skill=skill or None,
                tag=tag or None,
                limit=limit,
                offset=offset,
            )
            items = [
                {
                    "id": p.id,
                    "public_id": p.public_id,
                    "linkedin_url": p.linkedin_url,
                    "full_name": p.full_name or p.public_id,
                    "headline": p.headline,
                    "current_role": p.current_role,
                    "current_company": p.current_company,
                    "location": p.location,
                    "country": p.country,
                    "email": p.email,
                    "followers_count": p.followers_count,
                    "connections_count": p.connections_count,
                    "skills": [ps.skill.name for ps in p.profile_skills if ps.skill][:8],
                    "experiences_count": len(p.experiences),
                    "educations_count": len(p.educations),
                    "tags": [t.strip() for t in (p.tags or "").split(",") if t.strip()],
                    "source": p.source,
                    "last_updated_at": p.last_updated_at.isoformat() if p.last_updated_at else None,
                }
                for p in profiles
            ]
            total = count_profiles(
                session,
                query=q or None,
                company=company or None,
                role=role or None,
                location=location or None,
                skill=skill or None,
                tag=tag or None,
            )
        return {"count": total, "returned": len(items), "offset": offset, "items": items}

    @app.get("/api/profiles/{profile_id}")
    def api_profile_detail(profile_id: int) -> dict[str, Any]:
        with db.session() as session:
            p = session.scalar(
                select(Profile)
                .options(
                    selectinload(Profile.experiences),
                    selectinload(Profile.educations),
                    selectinload(Profile.profile_skills).selectinload(ProfileSkill.skill),
                )
                .where(Profile.id == profile_id)
            )
            if p is None:
                raise HTTPException(status_code=404, detail="Perfil nao encontrado.")

            return {
                "id": p.id,
                "public_id": p.public_id,
                "linkedin_url": p.linkedin_url,
                "full_name": p.full_name or p.public_id,
                "headline": p.headline,
                "about": p.about,
                "current_role": p.current_role,
                "current_company": p.current_company,
                "location": p.location,
                "country": p.country,
                "industry": p.industry,
                "email": p.email,
                "website": p.website,
                "profile_pic_url": p.profile_pic_url,
                "connections_count": p.connections_count,
                "followers_count": p.followers_count,
                "source": p.source,
                "tags": [t.strip() for t in (p.tags or "").split(",") if t.strip()],
                "first_seen_at": p.first_seen_at.isoformat() if p.first_seen_at else None,
                "last_updated_at": p.last_updated_at.isoformat() if p.last_updated_at else None,
                "skills": [ps.skill.name for ps in p.profile_skills if ps.skill],
                "experiences": [
                    {
                        "company_name": e.company_name,
                        "company_url": e.company_url,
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
                "raw_json": p.raw_json,
            }

    @app.get("/api/queue")
    def api_queue(status: str | None = None, limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        with db.session() as session:
            stmt = select(ScrapeQueue).order_by(ScrapeQueue.priority.asc(), ScrapeQueue.id.desc()).limit(limit)
            if status:
                stmt = stmt.where(ScrapeQueue.status == status)
            rows = session.scalars(stmt).all()
            items = [
                {
                    "id": it.id,
                    "public_id": it.public_id,
                    "linkedin_url": it.linkedin_url,
                    "status": it.status,
                    "priority": it.priority,
                    "attempts": it.attempts,
                    "tags": it.tags,
                    "last_error": it.last_error,
                    "updated_at": it.updated_at.isoformat() if it.updated_at else None,
                }
                for it in rows
            ]
        return {"count": len(items), "items": items}

    @app.post("/api/queue/enqueue")
    def api_enqueue(body: EnqueueRequest) -> dict[str, Any]:
        st_cfg = _current_settings()
        with db.session() as session:
            summary = enqueue_urls(
                session,
                body.urls,
                priority=body.priority,
                tags=body.tags,
                refresh_days=st_cfg.profile_refresh_days,
                force=body.force,
            )
        log_buffer.add_manual(
            "INFO",
            f"Enfileiramento concluido: +{summary.added} nova(s), {summary.skipped_existing_queue} ja na fila, {summary.invalid} invalida(s).",
        )
        if summary.added > 0 or summary.requeued > 0:
            manager.wake()
        return asdict(summary)

    @app.post("/api/queue/retry-failed")
    def api_retry_failed() -> dict[str, Any]:
        with db.session() as session:
            res = session.execute(
                update(ScrapeQueue)
                .where(ScrapeQueue.status == "failed")
                .values(status="pending", attempts=0, next_retry_at=None, last_error=None)
            )
            count = res.rowcount or 0
        log_buffer.add_manual("INFO", f"{count} item(ns) com falha devolvido(s) para a fila.")
        return {"requeued": count}

    @app.post("/api/import/urls")
    async def api_import_urls(
        file: UploadFile = File(...),
        tags: str | None = Form(default=None),
        force: bool = Form(default=False),
    ) -> dict[str, Any]:
        st_cfg = _current_settings()
        suffix = Path(file.filename or "urls.txt").suffix or ".txt"
        content = await file.read()
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        try:
            with db.session() as session:
                summary = import_urls_from_file(
                    session,
                    tmp_path,
                    tags=tags,
                    refresh_days=st_cfg.profile_refresh_days,
                    force=force,
                )
        finally:
            tmp_path.unlink(missing_ok=True)
        log_buffer.add_manual(
            "INFO",
            f"Importacao de URLs ({file.filename}): +{summary.added} adicionada(s), {summary.invalid} invalida(s).",
        )
        return asdict(summary)

    @app.post("/api/import/profiles")
    async def api_import_profiles(
        file: UploadFile = File(...),
        source: str = Form(default="web_upload"),
        tags: str | None = Form(default=None),
    ) -> dict[str, Any]:
        suffix = Path(file.filename or "profiles.json").suffix or ".json"
        content = await file.read()
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        try:
            with db.session() as session:
                summary = import_profiles_from_file(session, tmp_path, source=source, tags=tags)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        log_buffer.add_manual(
            "INFO",
            f"Importacao de perfis ({file.filename}): {summary.created} criado(s), {summary.updated} atualizado(s).",
        )
        return asdict(summary)

    @app.post("/api/worker/start")
    def api_worker_start(body: WorkerActionRequest | None = None) -> dict[str, Any]:
        provider = body.provider if body else None
        return manager.start(_current_settings(), provider_name=provider)

    @app.post("/api/worker/stop")
    def api_worker_stop() -> dict[str, Any]:
        return manager.stop()

    @app.post("/api/worker/run-once")
    def api_worker_run_once(body: WorkerActionRequest | None = None) -> dict[str, Any]:
        provider = body.provider if body else None
        return manager.run_once(_current_settings(), provider_name=provider)

    @app.post("/api/account/cookie")
    def api_account_cookie(body: AccountCookieRequest) -> dict[str, Any]:
        """Sessão por cookie: não abre navegador nenhum (funciona em servidor sem tela)."""
        li_at = body.li_at.strip().strip('"').strip("'")
        if len(li_at) < 20:
            raise HTTPException(status_code=422, detail="Cole o valor completo do cookie li_at.")
        s = _current_settings()
        prov = AccountProfileProvider(s)
        cookies = [
            {
                "name": "li_at",
                "value": li_at,
                "domain": ".linkedin.com",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": True,
                "sameSite": "None",
            }
        ]
        jsession = body.jsessionid.strip().strip('"').strip("'")
        if jsession:
            cookies.append(
                {
                    "name": "JSESSIONID",
                    "value": jsession,
                    "domain": ".www.linkedin.com",
                    "path": "/",
                    "expires": -1,
                    "httpOnly": False,
                    "secure": True,
                    "sameSite": "None",
                }
            )
        prov.session_path.parent.mkdir(parents=True, exist_ok=True)
        prov.session_path.write_text(
            json.dumps({"cookies": cookies, "origins": []}), encoding="utf-8"
        )
        login_state["last_message"] = "Sessão salva por cookie (sem navegador)."
        logger.info("Sessão da conta salva por cookie em %s", prov.session_path)
        return {"connected": True, "saved": str(prov.session_path)}

    @app.get("/api/account/status")
    def api_account_status() -> dict[str, Any]:
        s = _current_settings()
        prov = AccountProfileProvider(s)
        return {
            "connected": prov.has_session(),
            "login_in_progress": bool(login_state["in_progress"]),
            "session_path": str(prov.session_path),
            "delay_seconds": s.account_delay_seconds,
            "max_profiles_per_day": s.account_max_profiles_per_day,
            "headless": s.account_headless,
            "last_message": login_state["last_message"],
        }

    @app.post("/api/account/login")
    def api_account_login() -> dict[str, Any]:
        import os as _os

        # Janela visível exige tela: no servidor (Linux sem DISPLAY) só existe o caminho do cookie.
        has_display = _os.name == "nt" or bool(_os.environ.get("DISPLAY"))
        if not has_display:
            raise HTTPException(
                status_code=503,
                detail="Servidor sem tela para abrir navegador. Use 'Conta do LinkedIn por cookie' na aba APIs & Conexões.",
            )
        try:
            import playwright.sync_api  # noqa: F401
        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Playwright não instalado nesta máquina. Use o cookie na aba APIs & Conexões.",
            )
        if login_state["in_progress"]:
            raise HTTPException(
                status_code=409,
                detail="Ja existe uma janela de login aberta aguardando voce concluir o login.",
            )
        st_cfg = _current_settings()
        login_state["in_progress"] = True
        login_state["last_message"] = "Abrindo navegador visivel para login manual..."

        def _do_login() -> None:
            try:
                log_buffer.add_manual(
                    "INFO",
                    "Abrindo navegador para login manual no LinkedIn. Faca login na janela que abrir (ate 5 min).",
                )
                interactive_account_login(st_cfg, timeout_seconds=300)
                login_state["last_message"] = "Conta conectada e sessao salva com sucesso."
                log_buffer.add_manual("INFO", "Sessao da conta LinkedIn salva com sucesso!")
            except Exception as exc:
                login_state["last_message"] = f"Falha no login: {exc}"
                log_buffer.add_manual("ERROR", f"Falha ao conectar conta LinkedIn: {exc}")
            finally:
                login_state["in_progress"] = False

        threading.Thread(target=_do_login, name="linkedin-account-login", daemon=True).start()
        return {
            "started": True,
            "message": "Janela do navegador sendo aberta para voce fazer login manualmente no LinkedIn.",
        }

    @app.post("/api/account/logout")
    def api_account_logout() -> dict[str, Any]:
        prov = AccountProfileProvider(_current_settings())
        removed = prov.clear_session()
        log_buffer.add_manual("INFO", "Sessao local da conta LinkedIn removida.")
        return {"removed": removed, "connected": False}

    def _serialize_campaign(c: SearchCampaign) -> dict[str, Any]:
        return {
            "id": c.id,
            "keywords": c.keywords,
            "location": c.location,
            "extra_terms": c.extra_terms,
            "tags": c.tags,
            "country_code": c.country_code,
            "max_pages": c.max_pages,
            "pages_fetched": c.pages_fetched,
            "discovered_count": c.discovered_count,
            "enabled": c.enabled,
            "last_error": c.last_error,
            "last_run_at": c.last_run_at.isoformat() if c.last_run_at else None,
        }

    @app.get("/api/campaigns")
    def api_list_campaigns() -> dict[str, Any]:
        with db.session() as session:
            items = [_serialize_campaign(c) for c in list_campaigns(session)]
        return {"count": len(items), "items": items}

    @app.post("/api/campaigns")
    def api_create_campaign(body: CampaignCreateRequest) -> dict[str, Any]:
        st_cfg = _current_settings()
        try:
            with db.session() as session:
                camp = create_campaign(
                    session,
                    keywords=body.keywords,
                    location=body.location,
                    extra_terms=body.extra_terms,
                    tags=body.tags,
                    country_code=body.country_code,
                    max_pages=body.max_pages,
                )
                camp_dict = _serialize_campaign(camp)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        log_buffer.add_manual(
            "INFO",
            f"Alvo automatico criado: '{camp_dict['keywords']}' ({camp_dict['location'] or 'qualquer local'}).",
        )

        discovery_info = None
        if body.discover_now:
            prov_name = (body.provider or st_cfg.provider).lower()
            try:
                res = run_campaign_discovery(
                    db,
                    st_cfg,
                    provider_name=prov_name,
                    campaign_id=camp_dict["id"],
                    pages=1,
                )
                if res:
                    discovery_info = asdict(res)
                    if res.urls_enqueued > 0:
                        manager.wake()
            except (QuotaExceededError, ProviderError) as exc:
                discovery_info = {"error": str(exc)}
                log_buffer.add_manual("WARNING", f"Busca imediata pausada: {exc}")

        with db.session() as session:
            fresh = session.get(SearchCampaign, camp_dict["id"])
            if fresh:
                camp_dict = _serialize_campaign(fresh)

        manager.wake()
        return {"campaign": camp_dict, "discovery": discovery_info}

    @app.post("/api/campaigns/{campaign_id}/discover")
    def api_discover_campaign(
        campaign_id: int,
        body: CampaignDiscoverRequest | None = None,
    ) -> dict[str, Any]:
        st_cfg = _current_settings()
        prov_name = ((body.provider if body else None) or st_cfg.provider).lower()
        pages = body.pages if body else 1
        # "Buscar +1 pág." precisa valer uma página: se o alvo já bateu o limite, sobe o limite.
        with db.session() as session:
            camp = session.get(SearchCampaign, campaign_id)
            if camp is not None and camp.pages_fetched >= camp.max_pages:
                camp.max_pages = camp.pages_fetched + max(1, pages)
        try:
            res = run_campaign_discovery(
                db,
                st_cfg,
                provider_name=prov_name,
                campaign_id=campaign_id,
                pages=pages,
            )
        except QuotaExceededError as exc:
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        if res is None:
            raise HTTPException(status_code=404, detail="Campanha nao encontrada.")
        if res.urls_enqueued > 0:
            manager.wake()
        return asdict(res)

    @app.post("/api/campaigns/{campaign_id}/toggle")
    def api_toggle_campaign(campaign_id: int, body: CampaignToggleRequest) -> dict[str, Any]:
        with db.session() as session:
            camp = toggle_campaign(session, campaign_id, body.enabled)
            if camp is None:
                raise HTTPException(status_code=404, detail="Campanha nao encontrada.")
            res = _serialize_campaign(camp)
        if body.enabled:
            manager.wake()
        return res

    @app.delete("/api/campaigns/{campaign_id}")
    def api_delete_campaign(campaign_id: int) -> dict[str, Any]:
        with db.session() as session:
            deleted = delete_campaign(session, campaign_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Campanha nao encontrada.")
        return {"deleted": True}

    @app.get("/api/logs")
    def api_logs(since_id: int = 0) -> dict[str, Any]:
        entries = log_buffer.get_since(since_id)
        last_id = entries[-1]["id"] if entries else since_id
        return {"last_id": last_id, "entries": entries}

    @app.post("/api/logs/clear")
    def api_logs_clear() -> dict[str, Any]:
        log_buffer.clear()
        return {"ok": True}

    @app.get("/api/export")
    def api_export(
        format: str = Query(default="csv", pattern="^(csv|xlsx|jsonl)$"),
        q: str | None = None,
        company: str | None = None,
        role: str | None = None,
        location: str | None = None,
        skill: str | None = None,
        tag: str | None = None,
    ) -> FileResponse:
        out_dir = PROJECT_ROOT / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_file = out_dir / f"linkedin_profiles_{ts}.{format}"
        with db.session() as session:
            export_profiles(
                session,
                out_file,
                fmt=format,
                query=q or None,
                company=company or None,
                role=role or None,
                location=location or None,
                skill=skill or None,
                tag=tag or None,
            )
        media_map = {
            "csv": "text/csv; charset=utf-8",
            "jsonl": "application/x-ndjson",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
        return FileResponse(path=out_file, filename=out_file.name, media_type=media_map[format])

    @app.get("/api/settings")
    def api_get_settings() -> dict[str, Any]:
        s = _current_settings()
        return {
            "provider": s.provider,
            "apify_token_configured": bool(s.apify_api_token),
            "apify_token_masked": _mask_token(s.apify_api_token),
            "apify_actor_id": s.apify_actor_id,
            "apify_input_mode": s.apify_input_mode,
            "brightdata_configured": bool(s.brightdata_api_key),
            "brightdata_masked": _mask_token(s.brightdata_api_key),
            "brightdata_max_per_day": s.brightdata_max_per_day,
            "pdl_configured": bool(s.pdl_api_key),
            "pdl_masked": _mask_token(s.pdl_api_key),
            "pdl_max_per_day": s.pdl_max_per_day,
            "scrapecreators_configured": bool(s.scrapecreators_api_key),
            "scrapecreators_masked": _mask_token(s.scrapecreators_api_key),
            "enrichlayer_configured": bool(s.enrichlayer_api_key),
            "enrichlayer_masked": _mask_token(s.enrichlayer_api_key),
            "serper_configured": bool(s.serper_api_key),
            "serper_masked": _mask_token(s.serper_api_key),
            "tavily_configured": bool(s.tavily_api_key),
            "tavily_masked": _mask_token(s.tavily_api_key),
            "serpapi_configured": bool(s.serpapi_api_key),
            "serpapi_masked": _mask_token(s.serpapi_api_key),
            "free_tier_max_monthly_usd": s.free_tier_max_monthly_usd,
            "max_profiles_per_day": s.max_profiles_per_day,
            "max_profiles_per_month": s.max_profiles_per_month,
            "batch_size": s.batch_size,
            "account_max_profiles_per_day": s.account_max_profiles_per_day,
            "account_delay_seconds": s.account_delay_seconds,
            "account_headless": s.account_headless,
            "database_url": s.database_url,
        }

    def _clean_secret(val: str) -> str:
        t = val.strip().strip('"').strip("'")
        if t.lower().startswith("bearer "):
            t = t[7:].strip()
        return t

    @app.post("/api/settings")
    def api_update_settings(body: SettingsUpdateRequest) -> dict[str, Any]:
        updates: dict[str, str] = {}
        if body.provider:
            updates["PROVIDER"] = body.provider.strip().lower()
        secret_map = (
            (body.apify_api_token, "APIFY_API_TOKEN"),
            (body.brightdata_api_key, "BRIGHTDATA_API_KEY"),
            (body.pdl_api_key, "PDL_API_KEY"),
            (body.scrapecreators_api_key, "SCRAPECREATORS_API_KEY"),
            (body.enrichlayer_api_key, "ENRICHLAYER_API_KEY"),
            (body.serper_api_key, "SERPER_API_KEY"),
            (body.tavily_api_key, "TAVILY_API_KEY"),
            (body.serpapi_api_key, "SERPAPI_API_KEY"),
        )
        for val, env_key in secret_map:
            if val is not None and val.strip():
                updates[env_key] = _clean_secret(val)

        if body.apify_actor_id:
            updates["APIFY_ACTOR_ID"] = body.apify_actor_id.strip()
        if body.apify_input_mode:
            updates["APIFY_INPUT_MODE"] = body.apify_input_mode.strip()
        if body.brightdata_max_per_day is not None:
            updates["BRIGHTDATA_MAX_PER_DAY"] = str(max(0, body.brightdata_max_per_day))
        if body.pdl_max_per_day is not None:
            updates["PDL_MAX_PER_DAY"] = str(max(0, body.pdl_max_per_day))
        if body.free_tier_max_monthly_usd is not None:
            updates["FREE_TIER_MAX_MONTHLY_USD"] = f"{max(0.0, body.free_tier_max_monthly_usd):.2f}"
        if body.max_profiles_per_day is not None:
            updates["MAX_PROFILES_PER_DAY"] = str(max(0, body.max_profiles_per_day))
        if body.max_profiles_per_month is not None:
            updates["MAX_PROFILES_PER_MONTH"] = str(max(0, body.max_profiles_per_month))
        if body.batch_size is not None:
            updates["BATCH_SIZE"] = str(max(1, body.batch_size))
        if body.account_max_profiles_per_day is not None:
            updates["ACCOUNT_MAX_PROFILES_PER_DAY"] = str(max(0, body.account_max_profiles_per_day))
        if body.account_delay_seconds is not None:
            updates["ACCOUNT_DELAY_SECONDS"] = str(max(5, body.account_delay_seconds))
        if body.account_headless is not None:
            updates["ACCOUNT_HEADLESS"] = "true" if body.account_headless else "false"

        if updates:
            _update_env_file(target_env, updates)
            settings_ref["current"] = load_settings(target_env, override=True)
            log_buffer.add_manual("INFO", f"Configuracoes atualizadas ({', '.join(updates.keys())}).")

        return api_get_settings()

    return app
