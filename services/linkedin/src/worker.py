"""Resilient 24/7 worker with dual zero-cost quota guards and crash recovery."""

from __future__ import annotations

import logging
import signal
import threading
import time
from dataclasses import dataclass

from .config import Settings
from .database import Database
from .providers import (
    AccountProfileProvider,
    IProyalProvider,
    ApifyProfileProvider,
    BrightDataProfileProvider,
    EnrichLayerProvider,
    MockProfileProvider,
    MultiApiPoolProvider,
    PeopleDataLabsProvider,
    ProfileProvider,
    ProviderError,
    QuotaExceededError,
    ScrapeCreatorsProvider,
    get_provider_daily_limit,
)
from .repository import (
    claim_next_batch,
    create_scrape_run,
    finish_scrape_run,
    get_daily_profiles_used,
    get_monthly_profiles_used,
    mark_queue_done,
    mark_queue_failed,
    record_daily_usage,
    recover_stale_locks,
    release_to_pending,
    upsert_profile,
)

logger = logging.getLogger(__name__)


@dataclass
class BatchCycleResult:
    status: str  # completed | idle | quota_paused | error
    collected: int = 0
    failed: int = 0
    estimated_cost_usd: float = 0.0
    message: str = ""


def build_provider(
    settings: Settings,
    override_name: str | None = None,
    db: Database | None = None,
) -> ProfileProvider:
    chosen = (override_name or settings.provider).strip().lower()
    if chosen == "auto":
        return MultiApiPoolProvider(settings, db=db)
    if chosen == "apify":
        return ApifyProfileProvider(settings)
    if chosen == "brightdata":
        return BrightDataProfileProvider(settings)
    if chosen == "pdl":
        return PeopleDataLabsProvider(settings)
    if chosen == "scrapecreators":
        return ScrapeCreatorsProvider(settings)
    if chosen == "enrichlayer":
        return EnrichLayerProvider(settings)
    if chosen == "iproyal":
        return IProyalProvider(settings)
    if chosen == "account":
        return AccountProfileProvider(settings)
    if chosen == "mock":
        return MockProfileProvider()
    raise ValueError(
        f"Provedor desconhecido: {chosen!r} "
        "(use 'auto', 'iproyal', 'apify', 'brightdata', 'pdl', 'scrapecreators', 'enrichlayer', 'account' ou 'mock')"
    )


class PipelineWorker:
    """24/7 continuous profile collection worker with strict Free Tier budget guard."""

    def __init__(
        self,
        db: Database,
        provider: ProfileProvider,
        settings: Settings,
    ) -> None:
        self.db = db
        self.provider = provider
        self.settings = settings
        self._stop_requested = False
        self._wake_event = threading.Event()

    def request_stop(self, *_args) -> None:
        logger.info("Sinal de parada recebido. Finalizando ciclo atual com seguranca...")
        self._stop_requested = True
        self._wake_event.set()

    def wake_up(self) -> None:
        """Interrupt idle sleep immediately when new URLs arrive in the queue."""
        self._wake_event.set()

    def _sleep_interruptible(self, seconds: int) -> None:
        self._wake_event.clear()
        end_at = time.monotonic() + max(0, seconds)
        while not self._stop_requested and time.monotonic() < end_at:
            remaining = max(0.0, end_at - time.monotonic())
            if self._wake_event.wait(timeout=min(1.0, remaining)):
                self._wake_event.clear()
                break

    def _check_all_quotas(self) -> tuple[bool, int, str]:
        """Enforce BOTH local daily/monthly limits AND remote/account readiness."""
        if self.provider.name == "auto":
            remote = self.provider.check_quota()
            if not remote.can_spend:
                return False, 0, remote.reason
            return True, self.settings.batch_size, remote.reason

        with self.db.session() as session:
            daily_used = get_daily_profiles_used(session, self.provider.name)
            monthly_used = get_monthly_profiles_used(session, self.provider.name)

        daily_cap = get_provider_daily_limit(self.settings, self.provider.name)
        allowed_batch = self.settings.batch_size

        if daily_cap > 0:
            daily_rem = daily_cap - daily_used
            if daily_rem <= 0:
                return (
                    False,
                    0,
                    f"Limite diario local atingido ({daily_used}/{daily_cap} perfis hoje para '{self.provider.name}').",
                )
            allowed_batch = min(allowed_batch, daily_rem)

        if self.settings.max_profiles_per_month > 0:
            monthly_rem = self.settings.max_profiles_per_month - monthly_used
            if monthly_rem <= 0:
                return (
                    False,
                    0,
                    f"Limite mensal local atingido ({monthly_used}/{self.settings.max_profiles_per_month} perfis no mes).",
                )
            allowed_batch = min(allowed_batch, monthly_rem)

        remote = self.provider.check_quota()
        if not remote.can_spend:
            return False, 0, remote.reason

        return True, max(1, allowed_batch), "OK"

    def run_once(self) -> BatchCycleResult:
        """Execute a single safe batch cycle."""
        with self.db.session() as session:
            recovered = recover_stale_locks(session, stale_minutes=self.settings.stale_lock_minutes)
            if recovered:
                logger.warning("Recuperados %d itens travados em 'processing' para 'pending'.", recovered)

        try:
            can_run, allowed_batch, reason = self._check_all_quotas()
        except ProviderError as exc:
            logger.error("Erro ao verificar cota do provedor: %s", exc)
            return BatchCycleResult(status="error", message=str(exc))

        if not can_run:
            logger.info("Worker em pausa por cota gratuita: %s", reason)
            return BatchCycleResult(status="quota_paused", message=reason)

        with self.db.session() as session:
            items = claim_next_batch(session, limit=allowed_batch)
            if items:
                claimed = [(it.id, it.public_id, it.linkedin_url, it.tags) for it in items]
                run = create_scrape_run(session, provider=self.provider.name, requested_count=len(claimed))
                run_id = run.id
            else:
                claimed = []
                run_id = None

        # Autonomous Discovery: if queue is empty, automatically discover new profile URLs from active campaigns!
        if not claimed:
            from .discovery import run_campaign_discovery

            try:
                disc = run_campaign_discovery(
                    self.db,
                    self.settings,
                    provider_name=self.provider.name,
                    pages=1,
                )
            except QuotaExceededError as exc:
                logger.warning("Cota esgotada durante busca automatica: %s", exc)
                return BatchCycleResult(status="quota_paused", message=str(exc))
            except ProviderError as exc:
                logger.error("Erro durante busca automatica de perfis: %s", exc)
                return BatchCycleResult(status="error", message=str(exc))

            if disc is None:
                return BatchCycleResult(
                    status="idle",
                    message="Fila vazia e nenhuma busca automatica ativa. Defina uma area/cargo no painel para achar perfis sozinho.",
                )

            if disc.urls_enqueued == 0:
                return BatchCycleResult(
                    status="completed",
                    collected=0,
                    failed=0,
                    estimated_cost_usd=disc.estimated_cost_usd,
                    message=disc.message,
                )

            with self.db.session() as session:
                items = claim_next_batch(session, limit=allowed_batch)
                if not items:
                    return BatchCycleResult(
                        status="completed",
                        collected=0,
                        failed=0,
                        estimated_cost_usd=disc.estimated_cost_usd,
                        message=disc.message,
                    )
                claimed = [(it.id, it.public_id, it.linkedin_url, it.tags) for it in items]
                run = create_scrape_run(session, provider=self.provider.name, requested_count=len(claimed))
                run_id = run.id

        urls = [row[2] for row in claimed]
        item_by_pid = {row[1]: row for row in claimed}
        item_by_url = {row[2]: row for row in claimed}

        logger.info("Coletando lote #%d com %d URL(s) via '%s'...", run_id, len(urls), self.provider.name)

        try:
            batch_result = self.provider.fetch_profiles(urls)
        except QuotaExceededError as exc:
            logger.warning("Cota gratuita esgotada durante lote #%d: %s", run_id, exc)
            with self.db.session() as session:
                release_to_pending(session, [row[0] for row in claimed])
                finish_scrape_run(
                    session,
                    run_id,
                    collected_count=0,
                    failed_count=0,
                    estimated_cost_usd=0.0,
                    remote_monthly_usd=None,
                    status="quota_paused",
                    notes=str(exc),
                )
            return BatchCycleResult(status="quota_paused", message=str(exc))
        except ProviderError as exc:
            logger.error("Falha transitoria no lote #%d: %s", run_id, exc)
            with self.db.session() as session:
                for item_id, _pid, _url, _tags in claimed:
                    mark_queue_failed(
                        session,
                        item_id,
                        str(exc),
                        max_retries=self.settings.max_retries,
                        backoff_seconds=self.settings.retry_backoff_seconds,
                    )
                finish_scrape_run(
                    session,
                    run_id,
                    collected_count=0,
                    failed_count=len(claimed),
                    estimated_cost_usd=0.0,
                    remote_monthly_usd=None,
                    status="error",
                    notes=str(exc),
                )
            return BatchCycleResult(status="error", failed=len(claimed), message=str(exc))

        collected = 0
        failed = 0
        handled_ids: set[int] = set()

        skipped_no_skills = 0
        with self.db.session() as session:
            for profile_data in batch_result.profiles:
                # Skills são o critério de entrada: perfil sem skill não entra no banco.
                if not getattr(profile_data, "skills", None):
                    skipped_no_skills += 1
                    if row := (item_by_pid.get(profile_data.public_id) or item_by_url.get(profile_data.linkedin_url)):
                        mark_queue_done(session, row[0])
                        handled_ids.add(row[0])
                    continue
                row = item_by_pid.get(profile_data.public_id) or item_by_url.get(profile_data.linkedin_url)
                if row and row[3]:
                    profile_data.tags = row[3]
                upsert_profile(session, profile_data)
                collected += 1
                if row:
                    mark_queue_done(session, row[0])
                    handled_ids.add(row[0])

            for err_url, err_msg in batch_result.failed_urls.items():
                row = item_by_url.get(err_url)
                if row and row[0] not in handled_ids:
                    mark_queue_failed(
                        session,
                        row[0],
                        err_msg,
                        max_retries=self.settings.max_retries,
                        backoff_seconds=self.settings.retry_backoff_seconds,
                    )
                    handled_ids.add(row[0])
                    failed += 1

            # Any claimed item still unhandled is marked failed with retry
            for item_id, _pid, _url, _tags in claimed:
                if item_id not in handled_ids:
                    mark_queue_failed(
                        session,
                        item_id,
                        "Item nao retornado na resposta do provedor.",
                        max_retries=self.settings.max_retries,
                        backoff_seconds=self.settings.retry_backoff_seconds,
                    )
                    failed += 1

            record_daily_usage(
                session,
                provider=self.provider.name,
                profiles_fetched=len(claimed),
                estimated_usd=batch_result.estimated_cost_usd,
            )
            finish_scrape_run(
                session,
                run_id,
                collected_count=collected,
                failed_count=failed,
                estimated_cost_usd=batch_result.estimated_cost_usd,
                remote_monthly_usd=batch_result.remote_monthly_usd,
                status="completed",
                notes=f"OK ({collected} salvos, {failed} falhas, {skipped_no_skills} sem skills)",
            )

        logger.info(
            "Lote #%d concluido: %d salvos, %d falhas, custo estimado US$ %.4f.",
            run_id,
            collected,
            failed,
            batch_result.estimated_cost_usd,
        )
        return BatchCycleResult(
            status="completed",
            collected=collected,
            failed=failed,
            estimated_cost_usd=batch_result.estimated_cost_usd,
            message=f"{collected} salvos, {failed} falhas, {skipped_no_skills} sem skills",
        )

    def run_forever(self) -> None:
        """Continuous 24/7 loop with graceful Ctrl+C shutdown and auto-pause on quota."""
        signal.signal(signal.SIGINT, self.request_stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, self.request_stop)

        logger.info(
            "Worker 24/7 iniciado (provider=%s, batch=%d, limite_dia=%d, limite_mes=%d, cap_usd=US$ %.2f).",
            self.provider.name,
            self.settings.batch_size,
            self.settings.max_profiles_per_day,
            self.settings.max_profiles_per_month,
            self.settings.free_tier_max_monthly_usd,
        )

        while not self._stop_requested:
            result = self.run_once()
            if self._stop_requested:
                break

            if result.status == "quota_paused":
                logger.info(
                    "Aguardando %d segundos antes de revalidar a cota gratuita...",
                    self.settings.quota_pause_seconds,
                )
                self._sleep_interruptible(self.settings.quota_pause_seconds)
            elif result.status == "idle":
                logger.debug("Fila vazia. Verificando novamente em %d segundos...", self.settings.poll_interval_seconds)
                self._sleep_interruptible(self.settings.poll_interval_seconds)
            else:
                self._sleep_interruptible(self.settings.poll_interval_seconds)

        logger.info("Worker finalizado com seguranca.")
