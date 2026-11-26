"""Apify API v2 provider with strict zero-cost Free Tier budget enforcement."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ..config import Settings
from ..normalizer import NormalizedProfile, normalize_linkedin_url, normalize_profile_payload
from .base import BatchFetchResult, ProfileProvider, ProviderError, QuotaExceededError, QuotaStatus

logger = logging.getLogger(__name__)

APIFY_BASE_URL = "https://api.apify.com/v2"


def _to_api_actor_id(actor_id: str) -> str:
    """Apify REST API v2 requires tilde (~) instead of slash (/) in path params."""
    return actor_id.strip().replace("/", "~")


def _sanitize_token(raw: str) -> str:
    tok = (raw or "").strip().strip('"').strip("'")
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return tok


class ApifyProfileProvider(ProfileProvider):
    """Cookieless Apify Actor client with mandatory pre-flight free-tier USD guard."""

    name = "apify"

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.token = _sanitize_token(settings.apify_api_token)
        self.actor_id = _to_api_actor_id(settings.apify_actor_id)
        self.input_mode = settings.apify_input_mode
        self.timeout_seconds = settings.apify_timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=APIFY_BASE_URL,
            timeout=httpx.Timeout(timeout=self.timeout_seconds + 30.0, connect=15.0),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self) -> dict[str, str]:
        if not self.token:
            raise ProviderError(
                "APIFY_API_TOKEN nao configurado no arquivo .env. "
                "Crie uma conta gratuita em https://console.apify.com e adicione seu token."
            )
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def check_quota(self) -> QuotaStatus:
        """Query Apify /v2/users/me/limits (and /usage/monthly fallback) to enforce zero spend."""
        if not self.token:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                effective_cap_usd=self.settings.free_tier_max_monthly_usd,
                reason="APIFY_API_TOKEN ausente no .env",
            )

        try:
            resp = self._client.get("/users/me/limits", headers=self._headers())
            if resp.status_code == 401:
                return QuotaStatus(
                    provider=self.name,
                    can_spend=False,
                    effective_cap_usd=self.settings.free_tier_max_monthly_usd,
                    reason="Token do Apify invalido ou expirado (HTTP 401). Verifique seu Personal API Token.",
                )
            resp.raise_for_status()
            payload = resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(f"Falha ao consultar cota no Apify (/users/me/limits): {exc}") from exc

        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        limits = data.get("limits", {}) if isinstance(data, dict) else {}
        current = data.get("current", {}) if isinstance(data, dict) else {}

        account_max_usd = limits.get("maxMonthlyUsageUsd")
        used_usd = current.get("monthlyUsageUsd")

        if used_usd is None:
            used_usd = self._fetch_monthly_usage_fallback()

        used_float = float(used_usd) if used_usd is not None else 0.0
        account_max_float = float(account_max_usd) if account_max_usd is not None else None

        configured_cap = float(self.settings.free_tier_max_monthly_usd)
        margin = float(self.settings.free_tier_safety_margin_usd)

        if account_max_float is not None:
            effective_cap = min(configured_cap, max(0.0, account_max_float - margin))
        else:
            effective_cap = configured_cap

        if used_float >= effective_cap:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                monthly_used_usd=round(used_float, 4),
                monthly_limit_usd=account_max_float,
                effective_cap_usd=round(effective_cap, 4),
                reason=(
                    f"Trava de custo zero acionada: uso mensal US$ {used_float:.2f} "
                    f">= limite seguro US$ {effective_cap:.2f}"
                ),
            )

        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            monthly_used_usd=round(used_float, 4),
            monthly_limit_usd=account_max_float,
            effective_cap_usd=round(effective_cap, 4),
            reason="Cota gratuita disponivel",
        )

    def _fetch_monthly_usage_fallback(self) -> float | None:
        try:
            resp = self._client.get("/users/me/usage/monthly", headers=self._headers())
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get("data", {}) if isinstance(payload, dict) else {}
            if "totalUsageCreditsUsdAfterVolumeDiscount" in data:
                return float(data["totalUsageCreditsUsdAfterVolumeDiscount"])
            if "totalUsageCreditsUsdBeforeVolumeDiscount" in data:
                return float(data["totalUsageCreditsUsdBeforeVolumeDiscount"])
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.debug("Fallback /users/me/usage/monthly indisponivel: %s", exc)
        return None

    def _build_actor_input(self, urls: list[str]) -> dict[str, Any]:
        mode = self.input_mode.strip()
        if mode == "urls":
            return {"urls": urls}
        if mode == "startUrls":
            return {"startUrls": [{"url": u} for u in urls]}
        return {"profileUrls": urls}

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()

        # Pre-flight hard budget check BEFORE spending any free credits
        quota_before = self.check_quota()
        if not quota_before.can_spend:
            raise QuotaExceededError(quota_before.reason)

        body = self._build_actor_input(urls)
        params = {
            "timeout": str(self.timeout_seconds),
            "clean": "true",
            "format": "json",
        }

        try:
            resp = self._client.post(
                f"/acts/{self.actor_id}/run-sync-get-dataset-items",
                headers=self._headers(),
                params=params,
                json=body,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"Erro de rede ao chamar Actor Apify '{self.actor_id}': {exc}") from exc

        if resp.status_code == 401:
            raise ProviderError("Token do Apify invalido ou expirado (HTTP 401).")
        if resp.status_code == 402:
            raise QuotaExceededError("Apify retornou HTTP 402 (limite de creditos da conta atingido).")
        if resp.status_code == 403:
            raise ProviderError(
                f"Apify retornou HTTP 403 para o Actor '{self.actor_id}' "
                "(verifique se o Actor exige aluguel pago ou troque o Actor ID nas configuracoes)."
            )
        if resp.status_code == 429:
            raise ProviderError("Apify retornou HTTP 429 (rate limit temporario).")
        if resp.status_code >= 400:
            raise ProviderError(f"Apify retornou HTTP {resp.status_code}: {resp.text[:400]}")

        try:
            raw_items = resp.json()
        except ValueError as exc:
            raise ProviderError(f"Resposta JSON invalida do Apify: {exc}") from exc

        if not isinstance(raw_items, list):
            raise ProviderError(f"Resposta inesperada do Apify (esperado list, obtido {type(raw_items).__name__}).")

        requested_by_id: dict[str, str] = {}
        for url in urls:
            pid, canonical = normalize_linkedin_url(url)
            requested_by_id[pid] = canonical

        profiles: list[NormalizedProfile] = []
        matched_ids: set[str] = set()
        failed: dict[str, str] = {}

        for idx, item in enumerate(raw_items):
            if not isinstance(item, dict):
                continue
            if item.get("error"):
                err_url = item.get("url") or item.get("profileUrl") or (urls[idx] if idx < len(urls) else "")
                if err_url:
                    try:
                        pid, canonical = normalize_linkedin_url(str(err_url))
                        failed[canonical] = str(item["error"])
                        matched_ids.add(pid)
                    except ValueError:
                        pass
                continue

            fallback = urls[idx] if len(raw_items) == len(urls) else None
            try:
                norm = normalize_profile_payload(item, source=f"apify:{self.actor_id}", fallback_url=fallback)
                profiles.append(norm)
                matched_ids.add(norm.public_id)
            except ValueError as exc:
                logger.warning("Ignorando item invalido retornado pelo Apify: %s", exc)

        for pid, canonical in requested_by_id.items():
            if pid not in matched_ids:
                failed[canonical] = "Perfil nao retornado pelo Actor (pode estar privado ou inexistente)."

        # Measure real delta spent on this batch (best-effort)
        remote_after: float | None = quota_before.monthly_used_usd
        delta_usd = 0.0
        try:
            quota_after = self.check_quota()
            if quota_after.monthly_used_usd is not None:
                remote_after = quota_after.monthly_used_usd
                if quota_before.monthly_used_usd is not None:
                    delta_usd = max(0.0, round(quota_after.monthly_used_usd - quota_before.monthly_used_usd, 6))
        except Exception:
            pass

        return BatchFetchResult(
            profiles=profiles,
            failed_urls=failed,
            estimated_cost_usd=delta_usd,
            remote_monthly_usd=remote_after,
        )
