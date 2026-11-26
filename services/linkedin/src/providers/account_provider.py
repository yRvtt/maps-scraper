"""Account-based local Playwright provider with manual user login & strict safety stops.

IMPORTANT:
- Uses standard Playwright with NO stealth plugins, NO identity spoofing, and NO CAPTCHA bypass.
- Authentication is performed manually by the user in a visible browser window; passwords are
  never stored. Only standard Playwright storage_state is saved locally.
- Immediately pauses and raises QuotaExceededError if LinkedIn requests login, checkpoint,
  or CAPTCHA verification so the user can handle it manually.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT, Settings
from ..normalizer import (
    NormalizedEducation,
    NormalizedExperience,
    NormalizedProfile,
    normalize_linkedin_url,
)
from .base import BatchFetchResult, ProfileProvider, ProviderError, QuotaExceededError, QuotaStatus

logger = logging.getLogger(__name__)

BLOCKED_URL_PATTERNS = (
    "/login",
    "/authwall",
    "/checkpoint",
    "/challenge",
    "/uas/",
    "/security-verification",
)

# Pure DOM extraction script reading standard visible LinkedIn profile sections.
EXTRACT_PROFILE_JS = r"""
() => {
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const pickText = (selectors, root = document) => {
    for (const sel of selectors) {
      const el = root.querySelector(sel);
      if (el && clean(el.innerText)) return clean(el.innerText);
    }
    return null;
  };

  const fullName = pickText([
    "h1.text-heading-xlarge",
    "main h1",
    "section.artdeco-card h1",
  ]);
  const headline = pickText([
    ".text-body-medium.break-words",
    "main section .text-body-medium",
  ]);
  const location = pickText([
    ".text-body-small.inline.t-black--light.break-words",
    "span.text-body-small.inline.t-black--light",
  ]);

  const findSectionByAnchor = (anchorId) => {
    const anchor = document.getElementById(anchorId);
    if (!anchor) return null;
    return anchor.closest("section") || anchor.parentElement;
  };

  let about = null;
  const aboutSec = findSectionByAnchor("about");
  if (aboutSec) {
    const span = aboutSec.querySelector("div.inline-show-more-text span[aria-hidden='true']") ||
                 aboutSec.querySelector("span[aria-hidden='true']");
    if (span) about = clean(span.innerText);
  }

  const readHiddenSpans = (li) => {
    const spans = Array.from(li.querySelectorAll("span[aria-hidden='true']"))
      .map((s) => clean(s.innerText))
      .filter(Boolean);
    return spans.filter((v, i, arr) => i === 0 || v !== arr[i - 1]);
  };

  const experiences = [];
  const expSec = findSectionByAnchor("experience");
  if (expSec) {
    const items = expSec.querySelectorAll("ul > li.artdeco-list__item, ul > li");
    for (const li of items) {
      const texts = readHiddenSpans(li);
      if (texts.length >= 2) {
        experiences.push({
          title: texts[0] || null,
          company: texts[1] || null,
          dates: texts[2] || null,
          location: texts[3] || null,
          description: texts.length > 4 ? texts.slice(4).join(" ") : null,
        });
      }
      if (experiences.length >= 15) break;
    }
  }

  const educations = [];
  const eduSec = findSectionByAnchor("education");
  if (eduSec) {
    const items = eduSec.querySelectorAll("ul > li.artdeco-list__item, ul > li");
    for (const li of items) {
      const texts = readHiddenSpans(li);
      if (texts.length >= 1) {
        educations.push({
          school: texts[0] || null,
          degree: texts[1] || null,
          dates: texts[2] || null,
        });
      }
      if (educations.length >= 10) break;
    }
  }

  const skills = [];
  const skillsSec = findSectionByAnchor("skills");
  if (skillsSec) {
    const items = skillsSec.querySelectorAll("ul > li");
    for (const li of items) {
      const texts = readHiddenSpans(li);
      if (texts[0] && texts[0].length <= 80 && !skills.includes(texts[0])) {
        skills.push(texts[0]);
      }
      if (skills.length >= 25) break;
    }
  }

  return {
    url: window.location.href,
    title: document.title,
    fullName,
    headline,
    location,
    about,
    experiences,
    educations,
    skills,
  };
}
"""


def proxy_options(settings: Settings) -> dict[str, Any]:
    """Proxy residencial da conta: ACCOUNT_PROXY=http://user:pass@host:port."""
    from urllib.parse import urlparse

    raw = (getattr(settings, "account_proxy", "") or "").strip()
    if not raw:
        return {}
    parsed = urlparse(raw)
    if not parsed.hostname:
        return {}
    proxy: dict[str, Any] = {
        "server": f"{parsed.scheme or 'http'}://{parsed.hostname}:{parsed.port or 80}"
    }
    if parsed.username:
        proxy["username"] = parsed.username
    if parsed.password:
        proxy["password"] = parsed.password
    return {"proxy": proxy}


def _resolve_session_path(raw_path: str) -> Path:
    p = Path(raw_path)
    if not p.is_absolute():
        p = (PROJECT_ROOT / p).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _launch_chromium(playwright_obj, *, headless: bool, channel: str = "auto"):
    """Launch available Chromium-based browser cleanly without stealth tricks."""
    pref = (channel or "auto").strip().lower()
    candidates: list[str | None]
    if pref == "auto":
        if os.path.exists(playwright_obj.chromium.executable_path):
            candidates = [None, "chrome", "msedge"]
        else:
            candidates = ["chrome", "msedge", None]
    elif pref == "chromium":
        candidates = [None]
    else:
        candidates = [pref]

    last_err: Exception | None = None
    for cand in candidates:
        try:
            kwargs: dict[str, Any] = {"headless": headless}
            if cand:
                kwargs["channel"] = cand
            return playwright_obj.chromium.launch(**kwargs)
        except Exception as exc:
            last_err = exc
            continue

    raise ProviderError(
        "Nao foi possivel iniciar um navegador Chromium (Chrome, Edge ou Playwright Chromium). "
        f"Instale o Google Chrome/Edge ou execute 'playwright install chromium'. Detalhe: {last_err}"
    )


def _split_date_range(date_str: str | None) -> tuple[str | None, str | None, bool]:
    if not date_str:
        return None, None, False
    # Strip trailing duration after middle dot (e.g. "Jan 2022 - Present · 2 yrs")
    core = date_str.split("·")[0].strip()
    parts = re.split(r"\s*[-–—]\s*", core, maxsplit=1)
    start = parts[0].strip() if parts and parts[0].strip() else None
    end = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    is_current = bool(end and end.lower() in ("present", "atual", "o momento", "current"))
    return start, (None if is_current else end), is_current


def _normalize_dom_payload(raw: dict[str, Any], canonical_url: str, public_id: str) -> NormalizedProfile:
    exps: list[NormalizedExperience] = []
    for item in raw.get("experiences") or []:
        if not isinstance(item, dict):
            continue
        company_raw = item.get("company") or ""
        company = company_raw.split("·")[0].strip() or None
        start, end, is_cur = _split_date_range(item.get("dates"))
        exps.append(
            NormalizedExperience(
                company_name=company,
                title=item.get("title"),
                location=item.get("location"),
                start_date=start,
                end_date=end,
                is_current=is_cur,
                description=item.get("description"),
            )
        )

    edus: list[NormalizedEducation] = []
    for item in raw.get("educations") or []:
        if not isinstance(item, dict):
            continue
        start, end, _ = _split_date_range(item.get("dates"))
        edus.append(
            NormalizedEducation(
                school_name=item.get("school"),
                degree=item.get("degree"),
                start_year=start,
                end_year=end,
            )
        )

    primary_exp = next((e for e in exps if e.is_current), exps[0] if exps else None)
    full_name = raw.get("fullName")
    parts = (full_name or "").split()
    first = parts[0] if parts else None
    last = " ".join(parts[1:]) if len(parts) > 1 else None

    return NormalizedProfile(
        public_id=public_id,
        linkedin_url=canonical_url,
        full_name=full_name,
        first_name=first,
        last_name=last,
        headline=raw.get("headline"),
        about=raw.get("about"),
        location=raw.get("location"),
        current_company=primary_exp.company_name if primary_exp else None,
        current_role=primary_exp.title if primary_exp else None,
        source="account:playwright",
        experiences=exps,
        educations=edus,
        skills=list(dict.fromkeys(raw.get("skills") or [])),
        raw_json=raw,
    )


def check_url_for_auth_or_checkpoint(url: str) -> str | None:
    low = (url or "").lower()
    for pat in BLOCKED_URL_PATTERNS:
        if pat in low:
            return pat
    return None


def interactive_account_login(settings: Settings, timeout_seconds: int = 300) -> Path:
    """Open a visible browser so the user logs into LinkedIn manually and save session state."""
    from playwright.sync_api import sync_playwright

    session_path = _resolve_session_path(settings.account_session_path)
    logger.info("Abrindo navegador visivel para login manual no LinkedIn...")

    with sync_playwright() as p:
        browser = _launch_chromium(p, headless=False, channel=settings.account_browser_channel)
        context = browser.new_context(viewport={"width": 1280, "height": 840})
        page = context.new_page()
        try:
            page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=30000)
            deadline = time.monotonic() + timeout_seconds
            logged_in = False
            while time.monotonic() < deadline:
                cur_url = (page.url or "").lower()
                if "linkedin.com" in cur_url and not check_url_for_auth_or_checkpoint(cur_url):
                    if any(seg in cur_url for seg in ("/feed", "/in/", "/mynetwork", "/jobs", "/messaging")):
                        logged_in = True
                        break
                time.sleep(1.0)

            if not logged_in:
                raise ProviderError(
                    "Tempo esgotado aguardando o login manual no LinkedIn. Tente novamente."
                )

            context.storage_state(path=str(session_path))
            logger.info("Sessao salva com sucesso em: %s", session_path)
            return session_path
        finally:
            context.close()
            browser.close()


class AccountProfileProvider(ProfileProvider):
    """Collects profiles using a user-authenticated local Playwright session."""

    name = "account"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.session_path = _resolve_session_path(settings.account_session_path)

    def has_session(self) -> bool:
        return self.session_path.exists() and self.session_path.stat().st_size > 10

    def clear_session(self) -> bool:
        if self.session_path.exists():
            self.session_path.unlink()
            return True
        return False

    def check_quota(self) -> QuotaStatus:
        if not self.has_session():
            return QuotaStatus(
                provider=self.name,
                can_spend=False,
                monthly_used_usd=0.0,
                monthly_limit_usd=0.0,
                effective_cap_usd=0.0,
                reason="Nenhuma conta conectada. Faca o login manual primeiro (Conectar Conta).",
            )
        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            monthly_used_usd=0.0,
            monthly_limit_usd=0.0,
            effective_cap_usd=0.0,
            reason=(
                f"Conta conectada (custo US$ 0.00 | limite conservador: "
                f"{self.settings.account_max_profiles_per_day}/dia, pausa {self.settings.account_delay_seconds}s)"
            ),
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        if not urls:
            return BatchFetchResult()
        if not self.has_session():
            raise QuotaExceededError("Sessao de conta nao encontrada. Conecte sua conta primeiro.")

        from playwright.sync_api import sync_playwright

        profiles: list[NormalizedProfile] = []
        failed: dict[str, str] = {}

        with sync_playwright() as p:
            browser = _launch_chromium(
                p,
                headless=self.settings.account_headless,
                channel=self.settings.account_browser_channel,
            )
            context = browser.new_context(
                storage_state=str(self.session_path),
                viewport={"width": 1280, "height": 900},
                **proxy_options(self.settings),
            )
            page = context.new_page()

            try:
                for idx, raw_url in enumerate(urls):
                    public_id, canonical = normalize_linkedin_url(raw_url)
                    if idx > 0 and self.settings.account_delay_seconds > 0:
                        logger.info(
                            "Aguardando %ds antes do proximo perfil (ritmo conservador)...",
                            self.settings.account_delay_seconds,
                        )
                        time.sleep(self.settings.account_delay_seconds)

                    try:
                        response = page.goto(canonical, wait_until="domcontentloaded", timeout=35000)
                    except Exception as exc:
                        text = str(exc)
                        if "ERR_TOO_MANY_REDIRECTS" in text or "net::ERR_" in text:
                            raise QuotaExceededError(
                                "LinkedIn bloqueou este IP (checagem do Cloudflare/authwall). "
                                "Use proxy residencial ou rode a coleta na sua maquina. "
                                f"Detalhe: {text[:80]}"
                            ) from exc
                        raise
                    status_code = response.status if response else 200
                    if status_code in (429, 999):
                        raise QuotaExceededError(
                            f"LinkedIn retornou HTTP {status_code}. Worker pausado automaticamente."
                        )

                    blocked = check_url_for_auth_or_checkpoint(page.url)
                    if blocked:
                        raise QuotaExceededError(
                            f"LinkedIn redirecionou para '{blocked}' (login/verificacao/CAPTCHA). "
                            "Coleta pausada automaticamente — resolva manualmente e reconecte a sessao."
                        )

                    # Allow main profile card to render cleanly
                    try:
                        page.wait_for_selector("main h1", timeout=10000)
                    except Exception:
                        pass

                    if status_code == 404:
                        failed[canonical] = "Perfil nao encontrado (HTTP 404)."
                        continue

                    raw_dom = page.evaluate(EXTRACT_PROFILE_JS)
                    if not isinstance(raw_dom, dict) or not raw_dom.get("fullName"):
                        failed[canonical] = "Nao foi possivel extrair dados visiveis do perfil."
                        continue

                    profiles.append(_normalize_dom_payload(raw_dom, canonical, public_id))

                # Persist refreshed session cookies cleanly
                context.storage_state(path=str(self.session_path))
            finally:
                context.close()
                browser.close()

        return BatchFetchResult(
            profiles=profiles,
            failed_urls=failed,
            estimated_cost_usd=0.0,
            remote_monthly_usd=0.0,
        )
