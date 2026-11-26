"""Configuration loader with strict free-tier cost guards."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_str(name: str, default: str) -> str:
    val = os.getenv(name)
    return val.strip() if val is not None and val.strip() != "" else default


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return int(val.strip())


def _env_float(name: str, default: float) -> float:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return float(val.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    provider: str
    apify_api_token: str
    apify_actor_id: str
    apify_input_mode: str
    apify_timeout_seconds: int
    brightdata_api_key: str
    brightdata_dataset_id: str
    brightdata_max_per_day: int
    pdl_api_key: str
    pdl_max_per_day: int
    scrapecreators_api_key: str
    scrapecreators_max_per_day: int
    enrichlayer_api_key: str
    enrichlayer_max_per_day: int
    serper_api_key: str
    tavily_api_key: str
    serpapi_api_key: str
    free_tier_max_monthly_usd: float
    free_tier_safety_margin_usd: float
    max_profiles_per_day: int
    max_profiles_per_month: int
    profile_refresh_days: int
    account_session_path: str
    account_browser_channel: str
    account_headless: bool
    account_proxy: str
    iproyal_token: str
    account_delay_seconds: int
    account_max_profiles_per_day: int
    batch_size: int
    poll_interval_seconds: int
    quota_pause_seconds: int
    max_retries: int
    retry_backoff_seconds: int
    stale_lock_minutes: int
    log_level: str

    def resolved_database_url(self) -> str:
        """Resolve relative SQLite paths against the project root."""
        if self.database_url.startswith("sqlite:///") and not self.database_url.startswith("sqlite:////"):
            rel_path = self.database_url[len("sqlite:///") :]
            if rel_path == ":memory:":
                return self.database_url
            path = Path(rel_path)
            if not path.is_absolute():
                full_path = (PROJECT_ROOT / path).resolve()
                full_path.parent.mkdir(parents=True, exist_ok=True)
                return f"sqlite:///{full_path.as_posix()}"
            path.parent.mkdir(parents=True, exist_ok=True)
        return self.database_url


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on", "sim")


def load_settings(env_file: Path | str | None = None, *, override: bool = False) -> Settings:
    """Load settings from .env file and environment variables."""
    target_env = Path(env_file) if env_file else (PROJECT_ROOT / ".env")
    if target_env.exists():
        load_dotenv(target_env, override=override)

    return Settings(
        database_url=_env_str("DATABASE_URL", "sqlite:///../../data/leads.db"),
        provider=_env_str("PROVIDER", "apify").lower(),
        apify_api_token=_env_str("APIFY_API_TOKEN", ""),
        apify_actor_id=_env_str("APIFY_ACTOR_ID", "harvestapi/linkedin-profile-scraper"),
        apify_input_mode=_env_str("APIFY_INPUT_MODE", "urls"),
        apify_timeout_seconds=_env_int("APIFY_TIMEOUT_SECONDS", 180),
        brightdata_api_key=_env_str("BRIGHTDATA_API_KEY", ""),
        brightdata_dataset_id=_env_str("BRIGHTDATA_DATASET_ID", "gd_l1viktl72bvl7bjuj0"),
        brightdata_max_per_day=max(0, _env_int("BRIGHTDATA_MAX_PER_DAY", 0)),
        pdl_api_key=_env_str("PDL_API_KEY", ""),
        pdl_max_per_day=max(0, _env_int("PDL_MAX_PER_DAY", 0)),
        scrapecreators_api_key=_env_str("SCRAPECREATORS_API_KEY", ""),
        scrapecreators_max_per_day=max(0, _env_int("SCRAPECREATORS_MAX_PER_DAY", 0)),
        enrichlayer_api_key=_env_str("ENRICHLAYER_API_KEY", ""),
        enrichlayer_max_per_day=max(0, _env_int("ENRICHLAYER_MAX_PER_DAY", 0)),
        serper_api_key=_env_str("SERPER_API_KEY", ""),
        tavily_api_key=_env_str("TAVILY_API_KEY", ""),
        serpapi_api_key=_env_str("SERPAPI_API_KEY", ""),
        free_tier_max_monthly_usd=_env_float("FREE_TIER_MAX_MONTHLY_USD", 4.50),
        free_tier_safety_margin_usd=_env_float("FREE_TIER_SAFETY_MARGIN_USD", 0.30),
        max_profiles_per_day=max(0, _env_int("MAX_PROFILES_PER_DAY", 0)),
        max_profiles_per_month=max(0, _env_int("MAX_PROFILES_PER_MONTH", 0)),
        profile_refresh_days=_env_int("PROFILE_REFRESH_DAYS", 30),
        account_session_path=_env_str("ACCOUNT_SESSION_PATH", "data/linkedin_session.json"),
        account_browser_channel=_env_str("ACCOUNT_BROWSER_CHANNEL", "auto"),
        account_headless=_env_bool("ACCOUNT_HEADLESS", True),
        account_proxy=_env_str("ACCOUNT_PROXY", ""),
        iproyal_token=_env_str("IPROYAL_TOKEN", ""),
        account_delay_seconds=max(5, _env_int("ACCOUNT_DELAY_SECONDS", 45)),
        account_max_profiles_per_day=max(0, _env_int("ACCOUNT_MAX_PROFILES_PER_DAY", 0)),
        batch_size=max(1, _env_int("BATCH_SIZE", 10)),
        poll_interval_seconds=max(1, _env_int("POLL_INTERVAL_SECONDS", 5)),
        quota_pause_seconds=max(5, _env_int("QUOTA_PAUSE_SECONDS", 1800)),
        max_retries=max(1, _env_int("MAX_RETRIES", 3)),
        retry_backoff_seconds=max(10, _env_int("RETRY_BACKOFF_SECONDS", 300)),
        stale_lock_minutes=max(1, _env_int("STALE_LOCK_MINUTES", 30)),
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
    )
