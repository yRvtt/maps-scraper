"""Additional Free-Tier LinkedIn profile API providers (Bright Data, PDL, ScrapeCreators, Enrich Layer)."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from ..config import Settings
from ..normalizer import NormalizedProfile, normalize_linkedin_url, normalize_profile_payload
from .base import BatchFetchResult, ProfileProvider, ProviderError, QuotaExceededError, QuotaStatus

logger = logging.getLogger(__name__)


def _clean_key(raw: str) -> str:
    k = (raw or "").strip().strip('"').strip("'")
    if k.lower().startswith("bearer "):
        k = k[7:].strip()
    return k


class BrightDataProfileProvider(ProfileProvider):
    """Bright Data LinkedIn Profiles Dataset API (5,000 free records/month, no credit card)."""

    name = "brightdata"
    BASE_URL = "https://api.brightdata.com/datasets/v3"

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.api_key = _clean_key(settings.brightdata_api_key)
        self.dataset_id = settings.brightdata_dataset_id
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.BASE_URL,
            timeout=httpx.Timeout(timeout=180.0, connect=15.0),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def check_quota(self) -> QuotaStatus:
        if not self.api_key:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                reason="BRIGHTDATA_API_KEY nao configurada (5.000 registros/mes gratis sem cartao).",
            )
        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            monthly_used_usd=0.0,
            effective_cap_usd=0.0,
            reason=f"Bright Data pronto (limite local: {self.settings.brightdata_max_per_day}/dia)",
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()
        if not self.api_key:
            raise QuotaExceededError("BRIGHTDATA_API_KEY nao configurada.")

        payload = [{"url": u} for u in urls]
        try:
            resp = self._client.post(
                "/scrape",
                headers=self._headers(),
                params={
                    "dataset_id": self.dataset_id,
                    "format": "json",
                    "include_errors": "true",
                },
                json=payload,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"Erro de rede no Bright Data: {exc}") from exc

        if resp.status_code == 401:
            raise ProviderError("Token Bright Data invalido (HTTP 401).")
        if resp.status_code in (402, 429):
            raise QuotaExceededError(f"Limite gratuito Bright Data atingido (HTTP {resp.status_code}).")

        # Handle async snapshot response (202 Accepted -> poll snapshot)
        if resp.status_code == 202:
            snap_id = (resp.json() or {}).get("snapshot_id")
            if not snap_id:
                raise ProviderError("Bright Data retornou 202 sem snapshot_id.")
            raw_items = self._poll_snapshot(snap_id)
        elif resp.status_code >= 400:
            raise ProviderError(f"Bright Data retornou HTTP {resp.status_code}: {resp.text[:300]}")
        else:
            raw_items = resp.json()

        if isinstance(raw_items, dict):
            raw_items = [raw_items]
        if not isinstance(raw_items, list):
            raise ProviderError("Resposta inesperada do Bright Data.")

        return _parse_batch_records(raw_items, urls, source="brightdata")

    def _poll_snapshot(self, snapshot_id: str, max_wait_s: int = 120) -> list[dict[str, Any]]:
        deadline = time.monotonic() + max_wait_s
        while time.monotonic() < deadline:
            r = self._client.get(
                f"/snapshot/{snapshot_id}",
                headers=self._headers(),
                params={"format": "json"},
            )
            if r.status_code == 200:
                data = r.json()
                return data if isinstance(data, list) else [data]
            if r.status_code != 202:
                raise ProviderError(f"Bright Data snapshot erro HTTP {r.status_code}: {r.text[:250]}")
            time.sleep(4.0)
        raise ProviderError(f"Timeout aguardando snapshot Bright Data ({snapshot_id}).")


class PeopleDataLabsProvider(ProfileProvider):
    """People Data Labs Person Enrichment API (100 free records/month, no credit card)."""

    name = "pdl"
    BASE_URL = "https://api.peopledatalabs.com/v5"

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.api_key = _clean_key(settings.pdl_api_key)
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.BASE_URL, timeout=30.0)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def check_quota(self) -> QuotaStatus:
        if not self.api_key:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                reason="PDL_API_KEY nao configurada (100 registros/mes gratis).",
            )
        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            reason=f"People Data Labs pronto (limite local: {self.settings.pdl_max_per_day}/dia)",
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()
        if not self.api_key:
            raise QuotaExceededError("PDL_API_KEY nao configurada.")

        profiles: list[NormalizedProfile] = []
        failed: dict[str, str] = {}
        headers = {"X-Api-Key": self.api_key, "Accept": "application/json"}

        for raw_url in urls:
            pid, canonical = normalize_linkedin_url(raw_url)
            try:
                resp = self._client.get(
                    "/person/enrich",
                    headers=headers,
                    params={"profile": f"linkedin.com/in/{pid}", "min_likelihood": "4"},
                )
            except httpx.HTTPError as exc:
                failed[canonical] = f"Erro de rede PDL: {exc}"
                continue

            if resp.status_code == 401:
                raise ProviderError("Chave PDL invalida (HTTP 401).")
            if resp.status_code in (402, 429):
                raise QuotaExceededError(f"Limite gratuito People Data Labs atingido (HTTP {resp.status_code}).")
            if resp.status_code == 404:
                failed[canonical] = "Perfil nao encontrado na base do PDL (404)."
                continue
            if resp.status_code >= 400:
                failed[canonical] = f"PDL HTTP {resp.status_code}: {resp.text[:200]}"
                continue

            payload = resp.json()
            data = payload.get("data", payload) if isinstance(payload, dict) else {}
            mapped = _map_pdl_to_common(data, canonical)
            profiles.append(normalize_profile_payload(mapped, source="pdl", fallback_url=canonical))

        return BatchFetchResult(profiles=profiles, failed_urls=failed)


class ScrapeCreatorsProvider(ProfileProvider):
    """ScrapeCreators LinkedIn Profile API (100 free signup credits, x-api-key header)."""

    name = "scrapecreators"
    BASE_URL = "https://api.scrapecreators.com/v1"

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.api_key = _clean_key(settings.scrapecreators_api_key)
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.BASE_URL, timeout=45.0)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def check_quota(self) -> QuotaStatus:
        if not self.api_key:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                reason="SCRAPECREATORS_API_KEY nao configurada (100 creditos gratis no cadastro).",
            )
        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            reason=f"ScrapeCreators pronto (limite local: {self.settings.scrapecreators_max_per_day}/dia)",
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()
        if not self.api_key:
            raise QuotaExceededError("SCRAPECREATORS_API_KEY nao configurada.")

        profiles: list[NormalizedProfile] = []
        failed: dict[str, str] = {}
        headers = {"x-api-key": self.api_key, "Accept": "application/json"}

        for raw_url in urls:
            pid, canonical = normalize_linkedin_url(raw_url)
            try:
                resp = self._client.get(
                    "/linkedin/profile",
                    headers=headers,
                    params={"url": canonical, "handle": pid},
                )
            except httpx.HTTPError as exc:
                failed[canonical] = f"Erro de rede ScrapeCreators: {exc}"
                continue

            if resp.status_code == 401:
                raise ProviderError("Chave ScrapeCreators invalida (HTTP 401).")
            if resp.status_code in (402, 429):
                raise QuotaExceededError(f"Creditos ScrapeCreators esgotados (HTTP {resp.status_code}).")
            if resp.status_code >= 400:
                failed[canonical] = f"ScrapeCreators HTTP {resp.status_code}: {resp.text[:200]}"
                continue

            data = resp.json()
            if isinstance(data, dict):
                profiles.append(normalize_profile_payload(data, source="scrapecreators", fallback_url=canonical))
            else:
                failed[canonical] = "Resposta invalida do ScrapeCreators."

        return BatchFetchResult(profiles=profiles, failed_urls=failed)


class EnrichLayerProvider(ProfileProvider):
    """Enrich Layer (Proxycurl-compatible schema) Profile API (free trial credits)."""

    name = "enrichlayer"
    BASE_URL = "https://enrichlayer.com/api/v2"

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.api_key = _clean_key(settings.enrichlayer_api_key)
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.BASE_URL, timeout=45.0)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def check_quota(self) -> QuotaStatus:
        if not self.api_key:
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                reason="ENRICHLAYER_API_KEY nao configurada (creditos gratis no cadastro).",
            )
        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            reason=f"Enrich Layer pronto (limite local: {self.settings.enrichlayer_max_per_day}/dia)",
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()
        if not self.api_key:
            raise QuotaExceededError("ENRICHLAYER_API_KEY nao configurada.")

        profiles: list[NormalizedProfile] = []
        failed: dict[str, str] = {}
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}

        for raw_url in urls:
            _pid, canonical = normalize_linkedin_url(raw_url)
            try:
                resp = self._client.get(
                    "/profile",
                    headers=headers,
                    params={"url": canonical, "skills": "include"},
                )
            except httpx.HTTPError as exc:
                failed[canonical] = f"Erro de rede Enrich Layer: {exc}"
                continue

            if resp.status_code == 401:
                raise ProviderError("Chave Enrich Layer invalida (HTTP 401).")
            if resp.status_code in (402, 403, 429):
                raise QuotaExceededError(f"Creditos Enrich Layer esgotados (HTTP {resp.status_code}).")
            if resp.status_code >= 400:
                failed[canonical] = f"Enrich Layer HTTP {resp.status_code}: {resp.text[:200]}"
                continue

            data = resp.json()
            if isinstance(data, dict):
                profiles.append(normalize_profile_payload(data, source="enrichlayer", fallback_url=canonical))
            else:
                failed[canonical] = "Resposta invalida do Enrich Layer."

        return BatchFetchResult(profiles=profiles, failed_urls=failed)


def _map_pdl_to_common(data: dict[str, Any], canonical_url: str) -> dict[str, Any]:
    exps = []
    for item in data.get("experience") or []:
        if not isinstance(item, dict):
            continue
        comp = item.get("company") or {}
        title_obj = item.get("title") or {}
        exps.append(
            {
                "companyName": comp.get("name") if isinstance(comp, dict) else comp,
                "title": title_obj.get("name") if isinstance(title_obj, dict) else title_obj,
                "startDate": item.get("start_date"),
                "endDate": item.get("end_date"),
                "isCurrent": bool(item.get("is_primary")),
                "description": item.get("summary"),
            }
        )
    edus = []
    for item in data.get("education") or []:
        if not isinstance(item, dict):
            continue
        school = item.get("school") or {}
        degrees = item.get("degrees") or []
        majors = item.get("majors") or []
        edus.append(
            {
                "schoolName": school.get("name") if isinstance(school, dict) else school,
                "degreeName": degrees[0] if isinstance(degrees, list) and degrees else None,
                "fieldOfStudy": majors[0] if isinstance(majors, list) and majors else None,
                "startYear": item.get("start_date"),
                "endYear": item.get("end_date"),
            }
        )
    return {
        "linkedin_url": canonical_url,
        "full_name": data.get("full_name"),
        "first_name": data.get("first_name"),
        "last_name": data.get("last_name"),
        "headline": data.get("headline") or data.get("job_title"),
        "about": data.get("summary"),
        "location": data.get("location_name"),
        "country": data.get("location_country"),
        "industry": data.get("industry"),
        "current_company": data.get("job_company_name"),
        "current_role": data.get("job_title"),
        "skills": data.get("skills") or [],
        "experiences": exps,
        "educations": edus,
        "raw_pdl": data,
    }


def _parse_batch_records(
    raw_items: list[dict[str, Any]],
    urls: list[str],
    *,
    source: str,
) -> BatchFetchResult:
    requested_by_id: dict[str, str] = {}
    for u in urls:
        pid, canonical = normalize_linkedin_url(u)
        requested_by_id[pid] = canonical

    profiles: list[NormalizedProfile] = []
    matched_ids: set[str] = set()
    failed: dict[str, str] = {}

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        if item.get("error"):
            err_url = item.get("input", {}).get("url") if isinstance(item.get("input"), dict) else item.get("url")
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
            # Bright Data uses "name", "position", "current_company_name", "city", "country_code", "avatar"
            if "current_company" in item and isinstance(item["current_company"], dict):
                item = {
                    **item,
                    "current_company_name": item["current_company"].get("name"),
                }
            if "current_company_name" in item and not item.get("companyName"):
                item = {**item, "companyName": item["current_company_name"]}
            norm = normalize_profile_payload(item, source=source, fallback_url=fallback)
            profiles.append(norm)
            matched_ids.add(norm.public_id)
        except ValueError as exc:
            logger.warning("Ignorando item invalido do provedor '%s': %s", source, exc)

    for pid, canonical in requested_by_id.items():
        if pid not in matched_ids:
            failed[canonical] = f"Perfil nao retornado por '{source}'."

    return BatchFetchResult(profiles=profiles, failed_urls=failed)
