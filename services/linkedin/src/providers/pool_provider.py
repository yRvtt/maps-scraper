"""Multi-API Pool provider: runs ALL configured Free Tier APIs together with round-robin & failover."""

from __future__ import annotations

import logging
from typing import Callable

from ..config import Settings
from ..database import Database
from ..repository import get_daily_profiles_used, record_daily_usage
from .account_provider import AccountProfileProvider
from .iproyal_provider import IProyalProvider
from .apify_provider import ApifyProfileProvider
from .base import BatchFetchResult, ProfileProvider, ProviderError, QuotaExceededError, QuotaStatus
from .extra_providers import (
    BrightDataProfileProvider,
    EnrichLayerProvider,
    PeopleDataLabsProvider,
    ScrapeCreatorsProvider,
)

logger = logging.getLogger(__name__)


def get_provider_daily_limit(settings: Settings, provider_name: str) -> int:
    mapping = {
        "apify": settings.max_profiles_per_day,
        "brightdata": settings.brightdata_max_per_day,
        "pdl": settings.pdl_max_per_day,
        "scrapecreators": settings.scrapecreators_max_per_day,
        "enrichlayer": settings.enrichlayer_max_per_day,
        "account": settings.account_max_profiles_per_day,
        "mock": settings.max_profiles_per_day,
    }
    return mapping.get(provider_name, settings.max_profiles_per_day)


class MultiApiPoolProvider(ProfileProvider):
    """Combines ALL configured Free Tier APIs (and connected account) in parallel/round-robin.

    When one API reaches its free daily/monthly limit, automatically fails over to the next
    available provider without stopping the 24/7 worker.
    """

    name = "auto"

    def __init__(
        self,
        settings: Settings,
        db: Database | None = None,
        providers_override: list[ProfileProvider] | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self._rr_index = 0
        if providers_override is not None:
            self.providers = list(providers_override)
        else:
            self.providers = self._discover_configured_providers(settings)

    @staticmethod
    def _discover_configured_providers(settings: Settings) -> list[ProfileProvider]:
        # Priority order: highest free monthly volume first!
        candidates: list[tuple[bool, Callable[[], ProfileProvider]]] = [
            (bool(settings.brightdata_api_key.strip()), lambda: BrightDataProfileProvider(settings)),
            (bool(settings.apify_api_token.strip()), lambda: ApifyProfileProvider(settings)),
            (bool(settings.pdl_api_key.strip()), lambda: PeopleDataLabsProvider(settings)),
            (bool(settings.scrapecreators_api_key.strip()), lambda: ScrapeCreatorsProvider(settings)),
            (bool(settings.enrichlayer_api_key.strip()), lambda: EnrichLayerProvider(settings)),
        ]
        active: list[ProfileProvider] = [factory() for enabled, factory in candidates if enabled]

        # Include connected LinkedIn Playwright session if user connected an account
        acc = AccountProfileProvider(settings)
        if acc.has_session():
            active.append(acc)

        return active

    def close(self) -> None:
        for p in self.providers:
            if hasattr(p, "close"):
                p.close()

    def _provider_has_local_daily_room(self, provider_name: str) -> bool:
        if self.db is None:
            return True
        cap = get_provider_daily_limit(self.settings, provider_name)
        if cap <= 0:
            return True
        with self.db.session() as session:
            used = get_daily_profiles_used(session, provider_name)
        return used < cap

    def active_provider_names(self) -> list[str]:
        return [p.name for p in self.providers]

    def check_quota(self) -> QuotaStatus:
        if not self.providers:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                reason="Nenhuma API gratuita configurada. Adicione ao menos 1 token em 'APIs & Tokens'.",
            )

        ready: list[str] = []
        reasons: list[str] = []
        for p in self.providers:
            if not self._provider_has_local_daily_room(p.name):
                reasons.append(f"{p.name}: limite diario atingido")
                continue
            try:
                q = p.check_quota()
                if q.can_spend:
                    ready.append(p.name)
                else:
                    reasons.append(f"{p.name}: {q.reason}")
            except ProviderError as exc:
                reasons.append(f"{p.name}: {exc}")

        if ready:
            return QuotaStatus(
                provider=self.name,
                can_spend=True,
                monthly_used_usd=0.0,
                effective_cap_usd=self.settings.free_tier_max_monthly_usd,
                reason=f"Pool Multi-API ativo ({len(ready)} pronta(s): {', '.join(ready)})",
            )

        return QuotaStatus(
            provider=self.name,
            can_spend=False,
            reason="Todas as APIs do pool atingiram a cota gratuita: " + " | ".join(reasons[:3]),
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()
        if not self.providers:
            raise QuotaExceededError("Nenhuma API configurada no Pool Multi-API.")

        # Rotate starting provider (round-robin) so all configured free APIs share load
        n = len(self.providers)
        ordered = [self.providers[(self._rr_index + i) % n] for i in range(n)]
        self._rr_index = (self._rr_index + 1) % n

        pending_urls = list(urls)
        all_profiles = []
        final_failed: dict[str, str] = {}
        total_cost = 0.0
        last_remote_usd = None
        quota_errors: list[str] = []

        for prov in ordered:
            if not pending_urls:
                break
            if not self._provider_has_local_daily_room(prov.name):
                quota_errors.append(f"{prov.name}: limite diario local atingido")
                continue

            logger.info("Pool Multi-API -> usando '%s' para %d URL(s)...", prov.name, len(pending_urls))
            try:
                res = prov.fetch_profiles(pending_urls)
            except QuotaExceededError as exc:
                logger.warning("Provedor '%s' atingiu cota gratuita (%s). Alternando para proxima API...", prov.name, exc)
                quota_errors.append(f"{prov.name}: {exc}")
                continue
            except ProviderError as exc:
                logger.warning("Erro transitorio em '%s' (%s). Tentando proxima API do pool...", prov.name, exc)
                quota_errors.append(f"{prov.name}: {exc}")
                continue

            all_profiles.extend(res.profiles)
            total_cost += res.estimated_cost_usd
            if res.remote_monthly_usd is not None:
                last_remote_usd = res.remote_monthly_usd

            # Track per-provider daily usage independently so each API respects its own free cap
            if self.db is not None and (res.profiles or res.failed_urls):
                with self.db.session() as session:
                    record_daily_usage(
                        session,
                        provider=prov.name,
                        profiles_fetched=len(res.profiles) + len(res.failed_urls),
                        estimated_usd=res.estimated_cost_usd,
                    )

            succeeded_urls = {p.linkedin_url for p in res.profiles}
            # Any URL that failed on this provider can be retried on the next provider in the pool!
            next_pending = [u for u in pending_urls if u not in succeeded_urls]
            if not next_pending:
                pending_urls = []
                break
            pending_urls = next_pending
            final_failed = dict(res.failed_urls)

        if not all_profiles and pending_urls and quota_errors and not final_failed:
            raise QuotaExceededError("Todas as APIs do pool falharam/pausaram: " + " | ".join(quota_errors[:3]))

        # Keep failures only for URLs that were not resolved by any provider
        resolved_urls = {p.linkedin_url for p in all_profiles}
        unresolved_failed = {
            u: final_failed.get(u, "Nao coletado por nenhuma API disponivel no pool.")
            for u in pending_urls
            if u not in resolved_urls
        }

        return BatchFetchResult(
            profiles=all_profiles,
            failed_urls=unresolved_failed,
            estimated_cost_usd=round(total_cost, 6),
            remote_monthly_usd=last_remote_usd,
        )
