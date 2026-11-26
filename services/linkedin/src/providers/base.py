"""Abstract interface and shared types for profile data providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..normalizer import NormalizedProfile


class ProviderError(RuntimeError):
    """Transient or permanent provider failure."""


class QuotaExceededError(ProviderError):
    """Raised whenever a free-tier budget or rate limit would be exceeded."""


@dataclass
class QuotaStatus:
    provider: str
    can_spend: bool
    monthly_used_usd: float | None = None
    monthly_limit_usd: float | None = None
    effective_cap_usd: float | None = None
    reason: str = "OK"


@dataclass
class BatchFetchResult:
    profiles: list[NormalizedProfile] = field(default_factory=list)
    failed_urls: dict[str, str] = field(default_factory=dict)
    estimated_cost_usd: float = 0.0
    remote_monthly_usd: float | None = None


class ProfileProvider(ABC):
    """Adapter contract: swap providers without touching database or worker."""

    name: str = "base"

    @abstractmethod
    def check_quota(self) -> QuotaStatus:
        """Check whether the provider still has free-tier allowance available."""

    @abstractmethod
    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        """Fetch a batch of LinkedIn profile URLs and return normalized records."""
