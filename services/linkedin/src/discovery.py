"""Autonomous LinkedIn profile URL discovery (Model 1: Apify Search API, Model 2: Account Playwright)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import quote_plus

import httpx

from .config import Settings
from .database import Database
from .models import SearchCampaign, utcnow

# Termos derivados usados quando um alvo satura (ver _expand_campaign).
AUTO_PREFIX = "auto:"
EXPANSION_MODIFIERS = (
    "developer",
    "engineer",
    "analyst",
    "architect",
    "consultant",
    "specialist",
    "manager",
    "data engineer",
    "backend",
    "remote",
    "brasil",
    "sao paulo",
    "senior",
    "pleno",
    "junior",
    "freelancer",
)
from .normalizer import normalize_linkedin_url
from .providers import (
    AccountProfileProvider,
    ApifyProfileProvider,
    ProviderError,
    QuotaExceededError,
)
from .providers.account_provider import (
    _launch_chromium,
    check_url_for_auth_or_checkpoint,
)
from .repository import enqueue_urls, record_daily_usage

logger = logging.getLogger(__name__)

GOOGLE_SEARCH_ACTOR = "apify~google-search-scraper"
LINKEDIN_URL_IN_TEXT_RE = re.compile(
    r"https?://(?:[\w-]+\.)?linkedin\.com/in/[A-Za-z0-9%._-]+",
    re.IGNORECASE,
)


@dataclass
class DiscoveryResult:
    campaign_id: int
    provider: str
    urls_found: int
    urls_enqueued: int
    pages_run: int
    estimated_cost_usd: float = 0.0
    message: str = ""


def build_google_search_query(
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    country_code: str = "global",
) -> str:
    """Build a focused Google dork targeting public LinkedIn /in/ profiles."""
    cc = (country_code or "global").strip().lower()
    site_prefix = "site:br.linkedin.com/in/" if cc == "br" else "site:linkedin.com/in/"
    parts = [site_prefix]
    kw = (keywords or "").strip()
    if kw:
        parts.append(f'"{kw}"' if " " in kw and '"' not in kw else kw)
    loc = (location or "").strip()
    if loc:
        parts.append(f'"{loc}"' if " " in loc and '"' not in loc else loc)
    extra = (extra_terms or "").strip()
    if extra:
        parts.append(extra)
    return " ".join(parts)


def build_linkedin_people_query(
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
) -> str:
    parts = [p.strip() for p in (keywords, location, extra_terms) if p and p.strip()]
    return " ".join(parts)


def _extract_profile_urls_from_google_items(items: list[dict]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for page_obj in items:
        if not isinstance(page_obj, dict):
            continue
        organic = page_obj.get("organicResults") or []
        if not isinstance(organic, list):
            continue
        for res in organic:
            if not isinstance(res, dict):
                continue
            cand = str(res.get("url") or res.get("link") or "").strip()
            if not cand:
                continue
            try:
                pid, canonical = normalize_linkedin_url(cand)
                if pid not in seen:
                    seen.add(pid)
                    urls.append(canonical)
            except ValueError:
                # Try regex fallback if URL had nested redirect
                for m in LINKEDIN_URL_IN_TEXT_RE.findall(cand):
                    try:
                        pid, canonical = normalize_linkedin_url(m)
                        if pid not in seen:
                            seen.add(pid)
                            urls.append(canonical)
                    except ValueError:
                        pass
    return urls


def discover_via_apify_google(
    settings: Settings,
    *,
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    country_code: str = "global",
    max_pages: int = 2,
    client: httpx.Client | None = None,
) -> tuple[list[str], float]:
    """Discover LinkedIn profile URLs via Apify's official google-search-scraper (~$0.0045/page)."""
    apify = ApifyProfileProvider(settings, client=client)
    try:
        quota_before = apify.check_quota()
        if not quota_before.can_spend:
            raise QuotaExceededError(quota_before.reason)

        cc = (country_code or "global").strip().lower()
        query = build_google_search_query(keywords, location, extra_terms, country_code=cc)
        payload: dict = {
            "queries": query,
            "maxPagesPerQuery": max(1, min(10, int(max_pages))),
        }
        if cc and cc not in ("global", "any", "all"):
            payload["countryCode"] = cc
            if cc == "br":
                payload["languageCode"] = "pt-BR"
            elif cc in ("us", "gb", "ca", "au"):
                payload["languageCode"] = "en"
        logger.info("Descobrindo perfis via Apify Google Search: %s (%d pag., escopo=%s)", query, payload["maxPagesPerQuery"], cc)

        resp = apify._client.post(
            f"/acts/{GOOGLE_SEARCH_ACTOR}/run-sync-get-dataset-items",
            headers=apify._headers(),
            params={"timeout": "120", "clean": "true", "format": "json"},
            json=payload,
        )
        if resp.status_code == 401:
            raise ProviderError("Token do Apify invalido ou expirado (HTTP 401).")
        if resp.status_code == 402:
            raise QuotaExceededError("Limite de creditos gratuitos do Apify atingido (HTTP 402).")
        if resp.status_code >= 400:
            raise ProviderError(f"Erro no Apify Google Search (HTTP {resp.status_code}): {resp.text[:300]}")

        raw_items = resp.json()
        if not isinstance(raw_items, list):
            raise ProviderError("Resposta inesperada do Apify Google Search.")

        urls = _extract_profile_urls_from_google_items(raw_items)

        delta_usd = 0.0
        try:
            quota_after = apify.check_quota()
            if quota_before.monthly_used_usd is not None and quota_after.monthly_used_usd is not None:
                delta_usd = max(0.0, round(quota_after.monthly_used_usd - quota_before.monthly_used_usd, 6))
        except Exception:
            pass

        return urls, delta_usd
    finally:
        apify.close()


def discover_via_account_playwright(
    settings: Settings,
    *,
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    start_page: int = 1,
    pages_to_fetch: int = 1,
) -> list[str]:
    """Discover LinkedIn /in/ URLs using the user's connected LinkedIn account (Playwright)."""
    acc = AccountProfileProvider(settings)
    if not acc.has_session():
        raise QuotaExceededError("Nenhuma conta LinkedIn conectada. Clique em 'Conectar Conta (Login Manual)'.")

    from playwright.sync_api import sync_playwright

    query = build_linkedin_people_query(keywords, location, extra_terms)
    encoded = quote_plus(query)
    found: list[str] = []
    seen: set[str] = set()

    with sync_playwright() as p:
        browser = _launch_chromium(
            p,
            headless=settings.account_headless,
            channel=settings.account_browser_channel,
        )
        context = browser.new_context(
            storage_state=str(acc.session_path),
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()
        try:
            for offset in range(max(1, pages_to_fetch)):
                page_num = start_page + offset
                search_url = (
                    f"https://www.linkedin.com/search/results/people/"
                    f"?keywords={encoded}&origin=SWITCH_SEARCH_VERTICAL&page={page_num}"
                )
                logger.info("Buscando perfis via Conta LinkedIn (pag. %d): %s", page_num, query)
                resp = page.goto(search_url, wait_until="domcontentloaded", timeout=35000)
                if resp and resp.status in (429, 999):
                    raise QuotaExceededError(f"LinkedIn retornou HTTP {resp.status}. Busca pausada.")

                blocked = check_url_for_auth_or_checkpoint(page.url)
                if blocked:
                    raise QuotaExceededError(
                        f"LinkedIn pediu login/verificacao ('{blocked}'). Busca pausada automaticamente."
                    )

                try:
                    page.wait_for_selector("a[href*='/in/']", timeout=10000)
                except Exception:
                    pass

                hrefs = page.evaluate(
                    """() => Array.from(document.querySelectorAll("a[href*='/in/']"))
                        .map(a => a.href).filter(Boolean)"""
                )
                for href in hrefs or []:
                    try:
                        pid, canonical = normalize_linkedin_url(str(href))
                        if pid not in seen:
                            seen.add(pid)
                            found.append(canonical)
                    except ValueError:
                        continue

            context.storage_state(path=str(acc.session_path))
        finally:
            context.close()
            browser.close()

    return found


def discover_via_serper(
    settings: Settings,
    *,
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    country_code: str = "br",
    page_num: int = 1,
    client: httpx.Client | None = None,
) -> list[str]:
    """Discover LinkedIn /in/ URLs via Serper.dev (2,500 free Google searches, no card)."""
    api_key = settings.serper_api_key.strip()
    if not api_key:
        raise QuotaExceededError("SERPER_API_KEY nao configurada.")

    cc = (country_code or "global").strip().lower()
    query = build_google_search_query(keywords, location, extra_terms, country_code=cc)
    body: dict = {"q": query, "num": 20, "page": max(1, page_num)}
    if cc and cc not in ("global", "any", "all"):
        body["gl"] = cc
        body["hl"] = "pt-br" if cc == "br" else "en"

    own = client is None
    c = client or httpx.Client(timeout=25.0)
    try:
        logger.info("Descobrindo perfis via Serper (pag. %d): %s", page_num, query)
        resp = c.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json=body,
        )
        if resp.status_code in (401, 403):
            raise ProviderError("Chave Serper invalida (HTTP 401/403).")
        if resp.status_code in (402, 429):
            raise QuotaExceededError("Creditos gratuitos do Serper esgotados.")
        if resp.status_code >= 400:
            raise ProviderError(f"Serper retornou HTTP {resp.status_code}: {resp.text[:250]}")

        organic = (resp.json() or {}).get("organic") or []
        return _extract_urls_from_links([item.get("link", "") for item in organic if isinstance(item, dict)])
    finally:
        if own:
            c.close()


def discover_via_tavily(
    settings: Settings,
    *,
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    country_code: str = "br",
    client: httpx.Client | None = None,
) -> list[str]:
    """Discover LinkedIn /in/ URLs via Tavily Search API (1,000 free searches/month)."""
    api_key = settings.tavily_api_key.strip()
    if not api_key:
        raise QuotaExceededError("TAVILY_API_KEY nao configurada.")

    cc = (country_code or "global").strip().lower()
    parts = [keywords, location, extra_terms]
    if cc == "br" and not (location and "brasil" in location.lower()):
        parts.append("Brasil")
    query = " ".join(p.strip() for p in parts if p and p.strip())
    domains = ["br.linkedin.com"] if cc == "br" else ["linkedin.com"]

    own = client is None
    c = client or httpx.Client(timeout=30.0)
    try:
        logger.info("Descobrindo perfis via Tavily: %s (dominios=%s)", query, domains)
        resp = c.post(
            "https://api.tavily.com/search",
            headers={"Content-Type": "application/json"},
            json={
                "api_key": api_key,
                "query": f"{query} linkedin profile",
                "search_depth": "basic",
                "max_results": 20,
                "include_domains": domains,
            },
        )
        if resp.status_code == 401:
            raise ProviderError("Chave Tavily invalida (HTTP 401).")
        if resp.status_code in (402, 429):
            raise QuotaExceededError("Cota mensal gratuita do Tavily atingida.")
        if resp.status_code >= 400:
            raise ProviderError(f"Tavily retornou HTTP {resp.status_code}: {resp.text[:250]}")

        results = (resp.json() or {}).get("results") or []
        return _extract_urls_from_links([item.get("url", "") for item in results if isinstance(item, dict)])
    finally:
        if own:
            c.close()


def discover_via_serpapi(
    settings: Settings,
    *,
    keywords: str,
    location: str | None = None,
    extra_terms: str | None = None,
    country_code: str = "br",
    page_num: int = 1,
    client: httpx.Client | None = None,
) -> list[str]:
    """Discover LinkedIn /in/ URLs via SerpApi (250 free Google searches/month)."""
    api_key = settings.serpapi_api_key.strip()
    if not api_key:
        raise QuotaExceededError("SERPAPI_API_KEY nao configurada.")

    cc = (country_code or "global").strip().lower()
    query = build_google_search_query(keywords, location, extra_terms, country_code=cc)
    params: dict = {
        "engine": "google",
        "q": query,
        "api_key": api_key,
        "num": 20,
        "start": max(0, (page_num - 1) * 10),
    }
    if cc and cc not in ("global", "any", "all"):
        params["gl"] = cc
        params["hl"] = "pt-br" if cc == "br" else "en"

    own = client is None
    c = client or httpx.Client(timeout=30.0)
    try:
        logger.info("Descobrindo perfis via SerpApi (pag. %d): %s", page_num, query)
        resp = c.get("https://serpapi.com/search.json", params=params)
        if resp.status_code == 401:
            raise ProviderError("Chave SerpApi invalida (HTTP 401).")
        if resp.status_code in (402, 429):
            raise QuotaExceededError("Cota mensal gratuita do SerpApi atingida.")
        if resp.status_code >= 400:
            raise ProviderError(f"SerpApi retornou HTTP {resp.status_code}: {resp.text[:250]}")

        organic = (resp.json() or {}).get("organic_results") or []
        return _extract_urls_from_links([item.get("link", "") for item in organic if isinstance(item, dict)])
    finally:
        if own:
            c.close()


def _extract_urls_from_links(links: list[str]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for raw in links:
        cand = (raw or "").strip()
        if not cand:
            continue
        try:
            pid, canonical = normalize_linkedin_url(cand)
            if pid not in seen:
                seen.add(pid)
                urls.append(canonical)
        except ValueError:
            for m in LINKEDIN_URL_IN_TEXT_RE.findall(cand):
                try:
                    pid, canonical = normalize_linkedin_url(m)
                    if pid not in seen:
                        seen.add(pid)
                        urls.append(canonical)
                except ValueError:
                    pass
    return urls


def discover_via_mock(keywords: str, location: str | None = None, page_num: int = 1, count: int = 5) -> list[str]:
    slug_base = re.sub(r"[^a-z0-9]+", "-", f"{keywords}-{location or 'br'}".lower()).strip("-")[:30]
    return [f"https://www.linkedin.com/in/{slug_base}-p{page_num}-{i}" for i in range(1, count + 1)]


def _expand_campaign(db, camp_data: dict) -> str | None:
    """Cria o proximo alvo derivado (mesmo tema, termo novo) ate acabar as variacoes.

    É o que mantem a coleta rodando depois que o termo original satura: Tavily nao
    pagina, entao a unica forma de achar gente nova é mudar a consulta.
    """
    from .repository import create_campaign

    tags = (camp_data.get("tags") or "").strip()
    root = tags[len(AUTO_PREFIX) :] if tags.startswith(AUTO_PREFIX) else camp_data["keywords"]
    marker = AUTO_PREFIX + root
    with db.session() as session:
        used = {camp_data["keywords"].strip().lower()}
        used.update(
            campaign.keywords.strip().lower()
            for campaign in session.query(SearchCampaign).filter(SearchCampaign.tags == marker).all()
        )
        for modifier in EXPANSION_MODIFIERS:
            candidate = f"{root} {modifier}"
            if candidate.lower() in used:
                continue
            create_campaign(
                session,
                keywords=candidate,
                location=camp_data["location"],
                extra_terms=camp_data["extra_terms"],
                tags=marker,
                country_code=camp_data["country_code"],
                max_pages=1,
            )
            return candidate
    return None


def _expand_any(db) -> str | None:
    """Tenta derivar um termo novo a partir de qualquer tema já cadastrado."""
    with db.session() as session:
        campaigns = (
            session.query(SearchCampaign)
            .filter(SearchCampaign.enabled.is_(True))
            .order_by(SearchCampaign.last_run_at.desc(), SearchCampaign.id.desc())
            .limit(80)
            .all()
        )
        snapshot = [
            {
                "keywords": c.keywords,
                "location": c.location,
                "extra_terms": c.extra_terms,
                "tags": c.tags,
                "country_code": c.country_code,
            }
            for c in campaigns
        ]

    seen: set[str] = set()
    for data in snapshot:
        tags = (data["tags"] or "").strip()
        root = tags[len(AUTO_PREFIX) :] if tags.startswith(AUTO_PREFIX) else data["keywords"]
        if root in seen:
            continue
        seen.add(root)
        created = _expand_campaign(db, {**data, "id": 0, "pages_fetched": 1, "max_pages": 1})
        if created:
            return created
    # Todas as variações dos temas atuais acabaram: puxa um tema novo do que já foi coletado
    # (skill que aparece em 3+ perfis) e continua até a API de busca zerar.
    return _root_from_collected_data(db)


def _root_from_collected_data(db) -> str | None:
    from sqlalchemy import text

    from .repository import create_campaign

    with db.session() as session:
        rows = session.execute(
            text(
                "SELECT s.name, count(*) AS total FROM skills s "
                "JOIN profile_skills ps ON ps.skill_id = s.id "
                "GROUP BY s.name HAVING total >= 3 ORDER BY total DESC LIMIT 60"
            )
        ).all()
        known = set()
        for campaign in session.query(SearchCampaign).all():
            tags = (campaign.tags or "").strip()
            known.add((tags[len(AUTO_PREFIX) :] if tags.startswith(AUTO_PREFIX) else campaign.keywords).strip().lower())

    for name, _total in rows:
        skill = (name or "").strip()
        if not skill or skill.lower() in known:
            continue
        with db.session() as session:
            create_campaign(
                session,
                keywords=skill,
                tags=AUTO_PREFIX + skill,
                country_code="br",
                max_pages=1,
            )
        logger.info("Tema novo a partir dos perfis coletados: '%s'", skill)
        return skill
    return None


def run_campaign_discovery(
    db: Database,
    settings: Settings,
    *,
    provider_name: str,
    campaign_id: int | None = None,
    pages: int = 1,
    apify_client: httpx.Client | None = None,
) -> DiscoveryResult | None:
    """Run discovery for a specific campaign (or next active campaign) and enqueue found URLs."""
    from .repository import get_next_active_campaign

    with db.session() as session:
        if campaign_id is not None:
            camp = session.get(SearchCampaign, campaign_id)
        else:
            camp = get_next_active_campaign(session)
        if camp is None:
            camp_data = None
        else:
            camp_data = {
                "id": camp.id,
                "keywords": camp.keywords,
                "location": camp.location,
                "extra_terms": camp.extra_terms,
                "tags": camp.tags,
                "country_code": camp.country_code,
                "pages_fetched": camp.pages_fetched,
                "max_pages": camp.max_pages,
            }

    if camp_data is None:
        # Nenhum alvo com página livre: deriva um termo novo para a coleta não parar.
        created = _expand_any(db)
        if created is None:
            return None
        message = f"Todos os alvos saturaram; novo alvo criado: '{created}'."
        logger.info(message)
        return DiscoveryResult(
            campaign_id=0,
            provider=provider_name.strip().lower(),
            urls_found=0,
            urls_enqueued=0,
            pages_run=0,
            estimated_cost_usd=0.0,
            message=message,
        )

    prov = provider_name.strip().lower()
    remaining_pages = max(0, camp_data["max_pages"] - camp_data["pages_fetched"])
    if remaining_pages <= 0:
        created = _expand_campaign(db, camp_data)
        message = (
            f"Alvo '{camp_data['keywords']}' esgotado ({camp_data['pages_fetched']}/{camp_data['max_pages']} paginas)."
        )
        message += f" Novo alvo criado: '{created}'." if created else " Sem mais variacoes para criar."
        logger.info(message)
        with db.session() as session:
            c = session.get(SearchCampaign, camp_data["id"])
            if c:
                c.pages_fetched = min(c.pages_fetched, c.max_pages)
                c.last_run_at = utcnow()
        return DiscoveryResult(
            campaign_id=camp_data["id"],
            provider=prov,
            urls_found=0,
            urls_enqueued=0,
            pages_run=0,
            estimated_cost_usd=0.0,
            message=message,
        )

    pages_to_run = min(max(1, pages), remaining_pages)
    next_page = camp_data["pages_fetched"] + 1
    cost_usd = 0.0

    used_discovery_source = prov
    try:
        if prov == "mock":
            urls = discover_via_mock(camp_data["keywords"], camp_data["location"], page_num=next_page)
            new_pages_fetched = camp_data["pages_fetched"] + pages_to_run
        elif prov == "account":
            urls = discover_via_account_playwright(
                settings,
                keywords=camp_data["keywords"],
                location=camp_data["location"],
                extra_terms=camp_data["extra_terms"],
                start_page=next_page,
                pages_to_fetch=pages_to_run,
            )
            new_pages_fetched = camp_data["pages_fetched"] + pages_to_run
        else:
            # Free Search Cascade: Serper (2.5k free) -> Tavily (1k/mo free) -> SerpApi (250/mo free) -> Apify Google -> Account
            urls = []
            new_pages_fetched = camp_data["pages_fetched"] + pages_to_run
            errors: list[str] = []

            search_steps: list[tuple[str, bool]] = [
                ("serper", bool(settings.serper_api_key.strip())),
                ("tavily", bool(settings.tavily_api_key.strip())),
                ("serpapi", bool(settings.serpapi_api_key.strip())),
                ("apify", bool(settings.apify_api_token.strip()) or apify_client is not None),
            ]
            # If user explicitly chose apify and no free search keys exist, apify runs directly
            executed = False
            for src_name, is_ready in search_steps:
                if not is_ready:
                    continue
                try:
                    if src_name == "serper":
                        urls = discover_via_serper(
                            settings,
                            keywords=camp_data["keywords"],
                            location=camp_data["location"],
                            extra_terms=camp_data["extra_terms"],
                            country_code=camp_data["country_code"],
                            page_num=next_page,
                        )
                    elif src_name == "tavily":
                        urls = discover_via_tavily(
                            settings,
                            keywords=camp_data["keywords"],
                            location=camp_data["location"],
                            extra_terms=camp_data["extra_terms"],
                            country_code=camp_data["country_code"],
                        )
                    elif src_name == "serpapi":
                        urls = discover_via_serpapi(
                            settings,
                            keywords=camp_data["keywords"],
                            location=camp_data["location"],
                            extra_terms=camp_data["extra_terms"],
                            country_code=camp_data["country_code"],
                            page_num=next_page,
                        )
                    elif src_name == "apify":
                        total_pages = min(10, camp_data["pages_fetched"] + pages_to_run)
                        urls, cost_usd = discover_via_apify_google(
                            settings,
                            keywords=camp_data["keywords"],
                            location=camp_data["location"],
                            extra_terms=camp_data["extra_terms"],
                            country_code=camp_data["country_code"],
                            max_pages=total_pages,
                            client=apify_client,
                        )
                        new_pages_fetched = total_pages
                    used_discovery_source = src_name
                    executed = True
                    break
                except (QuotaExceededError, ProviderError) as exc:
                    logger.warning("Busca via '%s' indisponivel (%s). Tentando proxima API gratis...", src_name, exc)
                    errors.append(f"{src_name}: {exc}")

            if not executed:
                acc = AccountProfileProvider(settings)
                if acc.has_session():
                    urls = discover_via_account_playwright(
                        settings,
                        keywords=camp_data["keywords"],
                        location=camp_data["location"],
                        extra_terms=camp_data["extra_terms"],
                        start_page=next_page,
                        pages_to_fetch=pages_to_run,
                    )
                    used_discovery_source = "account"
                elif errors:
                    raise QuotaExceededError("Nenhuma API de busca disponivel: " + " | ".join(errors[:2]))
                else:
                    raise QuotaExceededError(
                        "Configure pelo menos 1 API de busca gratis (Serper, Tavily, SerpApi ou Apify) em 'APIs & Tokens'."
                    )
    except Exception as exc:
        with db.session() as session:
            c = session.get(SearchCampaign, camp_data["id"])
            if c:
                c.last_error = str(exc)[:1000]
                c.last_run_at = utcnow()
        raise

    tags = camp_data["tags"] or camp_data["keywords"][:40]
    exhausted = False
    with db.session() as session:
        enq = enqueue_urls(
            session,
            urls,
            priority=100,
            tags=tags,
            refresh_days=settings.profile_refresh_days,
        )
        c = session.get(SearchCampaign, camp_data["id"])
        if c:
            c.pages_fetched = new_pages_fetched
            # Tavily não pagina: uma busca devolve tudo o que aquele termo tem.
            # Sem perfis novos, repetir a mesma query só queima cota e enche o log.
            if used_discovery_source == "tavily" and enq.added + enq.requeued == 0:
                c.pages_fetched = c.max_pages
                exhausted = True
            c.discovered_count += enq.added + enq.requeued
            c.last_error = None
            c.last_run_at = utcnow()
        if cost_usd > 0:
            record_daily_usage(session, provider=used_discovery_source, profiles_fetched=0, estimated_usd=cost_usd)

    added_total = enq.added + enq.requeued
    msg = (
        f"Busca '{camp_data['keywords']}' ({used_discovery_source}): {len(urls)} perfil(is) encontrados, "
        f"+{added_total} novo(s) adicionados na fila (custo US$ {cost_usd:.4f})."
    )
    if exhausted:
        created = _expand_campaign(db, camp_data)
        msg += f" Termo esgotado; novo alvo: '{created}'." if created else " Sem mais variacoes para este tema."
    logger.info(msg)
    return DiscoveryResult(
        campaign_id=camp_data["id"],
        provider=used_discovery_source,
        urls_found=len(urls),
        urls_enqueued=added_total,
        pages_run=pages_to_run,
        estimated_cost_usd=cost_usd,
        message=msg,
    )
