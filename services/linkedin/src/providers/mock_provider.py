"""Deterministic zero-network mock provider for testing and local demonstrations."""

from __future__ import annotations

from ..normalizer import (
    NormalizedEducation,
    NormalizedExperience,
    NormalizedProfile,
    normalize_linkedin_url,
)
from .base import BatchFetchResult, ProfileProvider, QuotaStatus


class MockProfileProvider(ProfileProvider):
    """Generates realistic synthetic profiles without external requests or credits."""

    name = "mock"

    def check_quota(self) -> QuotaStatus:
        return QuotaStatus(
            provider=self.name,
            can_spend=True,
            monthly_used_usd=0.0,
            monthly_limit_usd=0.0,
            effective_cap_usd=0.0,
            reason="Modo mock local (custo zero, sem rede)",
        )

    def fetch_profiles(self, urls: list[str]) -> BatchFetchResult:
        profiles: list[NormalizedProfile] = []
        for url in urls:
            public_id, canonical = normalize_linkedin_url(url)
            pretty_name = " ".join(part.capitalize() for part in public_id.replace("_", "-").split("-") if part)
            parts = pretty_name.split()
            first = parts[0] if parts else public_id
            last = " ".join(parts[1:]) if len(parts) > 1 else ""

            profiles.append(
                NormalizedProfile(
                    public_id=public_id,
                    linkedin_url=canonical,
                    full_name=pretty_name,
                    first_name=first,
                    last_name=last,
                    headline=f"Senior Software Engineer | Python & Data Pipelines",
                    about=f"Perfil sintetico gerado em modo mock para validacao do banco ({public_id}).",
                    location="Sao Paulo, SP, Brasil",
                    country="Brasil",
                    industry="Technology, Information and Internet",
                    current_company="Acme Tech Brasil",
                    current_role="Senior Software Engineer",
                    connections_count=500,
                    followers_count=1250,
                    source="mock",
                    experiences=[
                        NormalizedExperience(
                            company_name="Acme Tech Brasil",
                            title="Senior Software Engineer",
                            location="Sao Paulo, SP",
                            start_date="2023-01",
                            end_date=None,
                            is_current=True,
                            description="Arquitetura de pipelines de dados e APIs em Python.",
                        ),
                        NormalizedExperience(
                            company_name="Startup Exemplo",
                            title="Backend Developer",
                            location="Remoto",
                            start_date="2020-03",
                            end_date="2022-12",
                            is_current=False,
                            description="Desenvolvimento de servicos REST e bancos relacionais.",
                        ),
                    ],
                    educations=[
                        NormalizedEducation(
                            school_name="Universidade de Sao Paulo",
                            degree="Bacharelado",
                            field_of_study="Ciencia da Computacao",
                            start_year="2016",
                            end_year="2020",
                        )
                    ],
                    skills=["Python", "SQL", "PostgreSQL", "Data Engineering"],
                    raw_json={"mock": True, "public_id": public_id, "linkedin_url": canonical},
                )
            )

        return BatchFetchResult(
            profiles=profiles,
            failed_urls={},
            estimated_cost_usd=0.0,
            remote_monthly_usd=0.0,
        )
