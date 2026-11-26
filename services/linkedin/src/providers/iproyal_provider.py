"""IPRoyal Web Scraper API provider.

Solves the datacenter-IP block: IPRoyal fetches the LinkedIn page with a real
browser and residential IP, we receive the HTML and extract it locally with the
same DOM script the account provider already uses (no network in that step).

Cost: 1 credit per profile. Token: IPROYAL_TOKEN in .env.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ..config import Settings
from ..normalizer import normalize_linkedin_url
from .account_provider import EXTRACT_PROFILE_JS, _normalize_dom_payload
from .base import BatchFetchResult, ProfileProvider, ProviderError, QuotaExceededError, QuotaStatus

logger = logging.getLogger(__name__)

ENDPOINT = "https://scrape.iproyal.com/v1/scrape"
USER_ENDPOINT = "https://scrape.iproyal.com/v1/user"


class IProyalProvider(ProfileProvider):
    name = "iproyal"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.token = (getattr(settings, "iproyal_token", "") or "").strip()
        self._playwright = None
        self._browser = None

    # ---- quota ----
    def check_quota(self) -> QuotaStatus:
        if not self.token:
            return QuotaStatus(self.name, False, reason="IPROYAL_TOKEN não configurado")
        try:
            response = httpx.get(
                USER_ENDPOINT,
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=30,
            )
            data = response.json()
            credits = int(data.get("credit_amount", 0) or 0)
            return QuotaStatus(
                self.name,
                credits > 0,
                reason=f"{credits} créditos ({data.get('status', '?')})",
            )
        except Exception as error:  # noqa: BLE001 - provisão externa
            return QuotaStatus(self.name, False, reason=f"falha ao consultar saldo: {error}"[:120])

    # ---- browser for static extraction ----
    def _ensure_browser(self):
        if self._browser is not None:
            return self._browser
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        return self._browser

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
            if self._playwright is not None:
                self._playwright.stop()
        except Exception:  # noqa: BLE001
            pass
        self._browser = None
        self._playwright = None

    # ---- scraping ----
    def _scrape_html(self, url: str) -> str:
        if not self.token:
            raise QuotaExceededError("IPROYAL_TOKEN não configurado.")
        payload: dict[str, Any] = {"source": "universal", "url": url}
        try:
            response = httpx.post(
                ENDPOINT,
                headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
                json=payload,
                timeout=120,
            )
        except Exception as error:  # noqa: BLE001
            raise ProviderError(f"IPRoyal indisponível: {error}") from error

        if response.status_code == 402:
            raise QuotaExceededError("IPRoyal sem créditos (402 insufficient_credit).")
        if response.status_code == 401:
            raise QuotaExceededError("Token da IPRoyal inválido (401).")
        if response.status_code == 422:
            raise ProviderError(f"IPRoyal bloqueou a página (422): {response.text[:120]}")
        if response.status_code != 200:
            raise ProviderError(f"IPRoyal HTTP {response.status_code}: {response.text[:120]}")

        data = response.json()
        results = data.get("results") or []
        if not results:
            raise ProviderError("IPRoyal sem resultado.")
        result = results[0]
        if int(result.get("status_code", 0)) != 200:
            raise ProviderError(f"LinkedIn respondeu {result.get('status_code')} para {url}")
        content = result.get("content")
        if isinstance(content, dict):
            content = content.get("html", "")
        if not content:
            raise ProviderError("IPRoyal devolveu HTML vazio.")
        return content

    def _extract(self, html: str) -> dict[str, Any]:
        browser = self._ensure_browser()
        page = browser.new_page()
        try:
            page.set_content(html, wait_until="domcontentloaded")
            return page.evaluate(EXTRACT_PROFILE_JS) or {}
        finally:
            page.close()

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        result = BatchFetchResult()
        for raw_url in urls:
            public_id, canonical = normalize_linkedin_url(raw_url)
            try:
                html = self._scrape_html(canonical)
                dom = self._extract(html)
            except QuotaExceededError:
                raise
            except Exception as error:  # noqa: BLE001
                logger.warning("IPRoyal falhou em %s: %s", canonical, error)
                result.failed_urls[canonical] = str(error)[:200]
                continue
            if not dom.get("fullName"):
                result.failed_urls[canonical] = "Perfil público sem dados visíveis."
                continue
            result.profiles.append(_normalize_dom_payload(dom, canonical, public_id))
        return result
