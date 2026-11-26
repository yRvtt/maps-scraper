"""Automated end-to-end test suite for LinkedIn Profile Pipeline."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from src.config import Settings
from src.database import Database
from src.importer import import_profiles_from_file, import_urls_from_file
from src.models import Profile, ScrapeQueue, utcnow
from src.normalizer import normalize_linkedin_url, normalize_profile_payload
from src.providers import ApifyProfileProvider, MockProfileProvider, QuotaExceededError
from src.repository import (
    create_campaign,
    claim_next_batch,
    enqueue_urls,
    export_profiles,
    get_stats,
    mark_queue_failed,
    recover_stale_locks,
    search_profiles,
    upsert_profile,
)
from src.discovery import _next_graph_root, run_campaign_discovery
from src.models import SearchCampaign, Skill
from src.worker import PipelineWorker


def _make_settings(db_path: Path, **overrides) -> Settings:
    defaults = dict(
        database_url=f"sqlite:///{db_path.as_posix()}",
        provider="mock",
        apify_api_token="test_token",
        apify_actor_id="dev_fusion/linkedin-profile-scraper",
        apify_input_mode="profileUrls",
        apify_timeout_seconds=30,
        brightdata_api_key="",
        brightdata_dataset_id="gd_l1viktl72bvl7bjuj0",
        brightdata_max_per_day=160,
        pdl_api_key="",
        pdl_max_per_day=5,
        scrapecreators_api_key="",
        scrapecreators_max_per_day=20,
        enrichlayer_api_key="",
        enrichlayer_max_per_day=20,
        serper_api_key="",
        tavily_api_key="",
        serpapi_api_key="",
        free_tier_max_monthly_usd=4.50,
        free_tier_safety_margin_usd=0.30,
        max_profiles_per_day=10,
        max_profiles_per_month=100,
        profile_refresh_days=30,
        account_session_path=str(db_path.parent / "linkedin_session.json"),
        account_browser_channel="auto",
        account_headless=True,
        account_proxy="",
        iproyal_token="",
        account_delay_seconds=5,
        account_max_profiles_per_day=15,
        batch_size=3,
        poll_interval_seconds=1,
        quota_pause_seconds=5,
        max_retries=2,
        retry_backoff_seconds=10,
        stale_lock_minutes=15,
        log_level="INFO",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_normalize_linkedin_url():
    pid, url = normalize_linkedin_url("https://br.linkedin.com/in/Maria-Silva-123/?trk=public_profile")
    assert pid == "maria-silva-123"
    assert url == "https://www.linkedin.com/in/maria-silva-123"

    pid2, url2 = normalize_linkedin_url("joao-santos")
    assert pid2 == "joao-santos"
    assert url2 == "https://www.linkedin.com/in/joao-santos"

    with pytest.raises(ValueError):
        normalize_linkedin_url("https://example.com/in/not-linkedin")

    with pytest.raises(ValueError):
        normalize_linkedin_url("https://www.linkedin.com/company/openai")


def test_upsert_deduplication_and_search(tmp_path: Path):
    db = Database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    db.create_tables()

    raw1 = {
        "linkedinUrl": "https://br.linkedin.com/in/ana-costa/",
        "fullName": "Ana Costa",
        "headline": "Data Engineer at Nubank",
        "location": "Sao Paulo, Brazil",
        "email": "ana@example.com",
        "experiences": [
            {
                "companyName": "Nubank",
                "title": "Senior Data Engineer",
                "startDate": {"year": 2022, "month": "May"},
                "endDate": {"text": "Present"},
                "isCurrent": True,
            }
        ],
        "educations": [{"schoolName": "USP", "degreeName": "BSc", "fieldOfStudy": "CS"}],
        "skills": ["Python", "SQL", "python"],
    }

    raw2 = {
        "linkedinUrl": "https://www.linkedin.com/in/ana-costa?utm_source=test",
        "fullName": "Ana Costa",
        "headline": "Staff Data Engineer at Nubank",
        "skills": ["Spark", "SQL"],
    }

    with db.session() as s:
        p1, created1 = upsert_profile(s, normalize_profile_payload(raw1, source="apify", tags="br,data"))
        assert created1 is True
        p2, created2 = upsert_profile(s, normalize_profile_payload(raw2, source="import", tags="vip"))
        assert created2 is False
        assert p1.id == p2.id
        # Preserved email from raw1 even though raw2 lacked it
        assert p2.email == "ana@example.com"
        assert p2.headline == "Staff Data Engineer at Nubank"
        assert "br" in (p2.tags or "") and "vip" in (p2.tags or "")

    with db.session() as s:
        res_skill = search_profiles(s, skill="spark")
        assert len(res_skill) == 1
        assert res_skill[0].public_id == "ana-costa"

        res_company = search_profiles(s, company="Nubank", location="Sao Paulo")
        assert len(res_company) == 1

        st = get_stats(s)
        assert st["profiles"] == 1
        assert st["experiences"] == 1
        assert st["educations"] == 1
        assert st["skills"] == 3  # Python, SQL, Spark (deduplicated case-insensitively)

    db.dispose()


def test_queue_recovery_and_retry_backoff(tmp_path: Path):
    db = Database(f"sqlite:///{(tmp_path / 'queue.db').as_posix()}")
    db.create_tables()

    with db.session() as s:
        summary = enqueue_urls(
            s,
            [
                "https://www.linkedin.com/in/user-a",
                "https://br.linkedin.com/in/user-a/?trk=dup",
                "https://www.linkedin.com/in/user-b",
                "https://invalid-site.com/foo",
            ],
            priority=50,
            tags="batch1",
        )
        assert summary.added == 2
        assert summary.skipped_existing_queue == 1
        assert summary.invalid == 1

    with db.session() as s:
        claimed = claim_next_batch(s, limit=1)
        assert len(claimed) == 1
        item = claimed[0]
        # Simulate crash lock older than 30 min
        item.locked_at = utcnow() - timedelta(minutes=45)

    with db.session() as s:
        recovered = recover_stale_locks(s, stale_minutes=15)
        assert recovered == 1

        claimed2 = claim_next_batch(s, limit=1)
        assert len(claimed2) == 1
        status1 = mark_queue_failed(s, claimed2[0].id, "timeout", max_retries=2, backoff_seconds=60)
        assert status1 == "pending"  # scheduled for retry
        status2 = mark_queue_failed(s, claimed2[0].id, "timeout again", max_retries=2, backoff_seconds=60)
        assert status2 == "failed"  # max retries exhausted

    db.dispose()


def test_apify_provider_enforces_zero_cost_guard(tmp_path: Path):
    settings = _make_settings(
        tmp_path / "apify.db",
        provider="apify",
        free_tier_max_monthly_usd=4.50,
        free_tier_safety_margin_usd=0.30,
    )

    actor_called = {"count": 0}

    def handler_over_budget(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/users/me/limits"):
            return httpx.Response(
                200,
                json={"data": {"limits": {"maxMonthlyUsageUsd": 5.0}, "current": {"monthlyUsageUsd": 4.55}}},
            )
        actor_called["count"] += 1
        return httpx.Response(200, json=[])

    client = httpx.Client(base_url="https://api.apify.com/v2", transport=httpx.MockTransport(handler_over_budget))
    provider = ApifyProfileProvider(settings, client=client)

    quota = provider.check_quota()
    assert quota.can_spend is False
    assert quota.monthly_used_usd == 4.55

    with pytest.raises(QuotaExceededError):
        provider.fetch_profiles(["https://www.linkedin.com/in/alguem"])
    assert actor_called["count"] == 0  # NEVER called actor when over cap!

    # Now simulate healthy free tier usage ($1.00 -> $1.02)
    usage_calls = {"n": 0}

    def handler_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/users/me/limits"):
            usage_calls["n"] += 1
            used = 1.00 if usage_calls["n"] == 1 else 1.02
            return httpx.Response(
                200,
                json={"data": {"limits": {"maxMonthlyUsageUsd": 5.0}, "current": {"monthlyUsageUsd": used}}},
            )
        if "run-sync-get-dataset-items" in request.url.path:
            assert "dev_fusion~linkedin-profile-scraper" in request.url.path
            return httpx.Response(
                200,
                json=[
                    {
                        "linkedinUrl": "https://www.linkedin.com/in/carlos-dev",
                        "fullName": "Carlos Dev",
                        "headline": "Python Engineer",
                        "skills": ["Python", "FastAPI"],
                    }
                ],
            )
        return httpx.Response(404)

    client_ok = httpx.Client(base_url="https://api.apify.com/v2", transport=httpx.MockTransport(handler_ok))
    provider_ok = ApifyProfileProvider(settings, client=client_ok)
    result = provider_ok.fetch_profiles(["https://www.linkedin.com/in/carlos-dev"])
    assert len(result.profiles) == 1
    assert result.profiles[0].full_name == "Carlos Dev"
    assert result.estimated_cost_usd == pytest.approx(0.02, abs=1e-4)
    assert result.remote_monthly_usd == 1.02


def test_worker_daily_limit_and_export(tmp_path: Path):
    settings = _make_settings(
        tmp_path / "worker.db",
        provider="mock",
        max_profiles_per_day=2,
        batch_size=5,
    )
    db = Database(settings.resolved_database_url())
    db.create_tables()

    with db.session() as s:
        enqueue_urls(
            s,
            [
                "https://www.linkedin.com/in/dev-um",
                "https://www.linkedin.com/in/dev-dois",
                "https://www.linkedin.com/in/dev-tres",
            ],
            tags="python-br",
        )

    worker = PipelineWorker(db, MockProfileProvider(), settings)

    # First cycle should respect daily cap of 2 even though batch_size=5
    res1 = worker.run_once()
    assert res1.status == "completed"
    assert res1.collected == 2

    # Second cycle must auto-pause because daily cap (2/2) is reached
    res2 = worker.run_once()
    assert res2.status == "quota_paused"

    # Third URL stays cleanly pending for next day
    with db.session() as s:
        st = get_stats(s, provider="mock")
        assert st["profiles"] == 2
        assert st["queue"]["done"] == 2
        assert st["queue"]["pending"] == 1

        csv_out = tmp_path / "out.csv"
        jsonl_out = tmp_path / "out.jsonl"
        xlsx_out = tmp_path / "out.xlsx"
        assert export_profiles(s, csv_out) == 2
        assert export_profiles(s, jsonl_out) == 2
        assert export_profiles(s, xlsx_out) == 2
        assert csv_out.exists() and jsonl_out.exists() and xlsx_out.exists()

    db.dispose()


def test_file_importers_urls_and_profiles(tmp_path: Path):
    db = Database(f"sqlite:///{(tmp_path / 'imp.db').as_posix()}")
    db.create_tables()

    urls_txt = tmp_path / "urls.txt"
    urls_txt.write_text(
        "# comentario\nhttps://www.linkedin.com/in/pessoa-1\nhttps://www.linkedin.com/in/pessoa-2\n",
        encoding="utf-8",
    )

    profiles_json = tmp_path / "profiles.json"
    profiles_json.write_text(
        json.dumps(
            [
                {
                    "profileUrl": "https://www.linkedin.com/in/julia-ml",
                    "fullName": "Julia ML",
                    "companyName": "AI Labs",
                    "jobTitle": "ML Engineer",
                    "skills": ["PyTorch", "Python"],
                }
            ]
        ),
        encoding="utf-8",
    )

    linkedin_csv = tmp_path / "Connections.csv"
    linkedin_csv.write_text(
        "Notes:\nWhen exporting your connection data...\n\n"
        "First Name,Last Name,URL,Email Address,Company,Position\n"
        "Lucas,Mendes,https://www.linkedin.com/in/lucas-mendes,lucas@example.com,Banco X,Tech Lead\n",
        encoding="utf-8",
    )

    with db.session() as s:
        q_sum = import_urls_from_file(s, urls_txt, tags="from-txt")
        assert q_sum.added == 2

        p_sum1 = import_profiles_from_file(s, profiles_json, source="json_dump")
        assert p_sum1.created == 1

        p_sum2 = import_profiles_from_file(s, linkedin_csv, source="linkedin_export")
        assert p_sum2.created == 1

        profiles = search_profiles(s, query="Lucas")
        assert len(profiles) == 1
        assert profiles[0].current_company == "Banco X"
        assert profiles[0].email == "lucas@example.com"

    db.dispose()


def test_web_app_endpoints_end_to_end(tmp_path: Path):
    from fastapi.testclient import TestClient
    from src.web_app import create_app

    db = Database(f"sqlite:///{(tmp_path / 'web.db').as_posix()}")
    db.create_tables()
    env_file = tmp_path / ".env"
    env_file.write_text("PROVIDER=mock\nMAX_PROFILES_PER_DAY=10\n", encoding="utf-8")

    app = create_app(env_file=env_file, db_override=db)
    client = TestClient(app)

    assert client.get("/").status_code == 200
    ov = client.get("/api/overview").json()
    assert ov["stats"]["profiles"] == 0

    enq = client.post(
        "/api/queue/enqueue",
        json={"urls": ["https://www.linkedin.com/in/web-test-user"], "tags": "ui-test"},
    )
    assert enq.status_code == 200
    assert enq.json()["added"] == 1

    run_res = client.post("/api/worker/run-once", json={"provider": "mock"})
    assert run_res.status_code == 200
    assert run_res.json()["collected"] == 1

    profs = client.get("/api/profiles?skill=Python").json()
    assert profs["count"] == 1
    pid = profs["items"][0]["id"]

    detail = client.get(f"/api/profiles/{pid}").json()
    assert detail["public_id"] == "web-test-user"
    assert len(detail["experiences"]) >= 1

    logs = client.get("/api/logs").json()
    assert len(logs["entries"]) >= 1

    acc_st = client.get("/api/account/status").json()
    assert acc_st["connected"] is False

    # Saving Apify token (even with accidental Bearer prefix) updates .env & live memory immediately
    upd = client.post(
        "/api/settings",
        json={
            "apify_api_token": "Bearer apify_api_1234567890abcd",
            "max_profiles_per_day": 40,
            "account_max_profiles_per_day": 20,
        },
    )
    assert upd.status_code == 200
    assert upd.json()["apify_token_configured"] is True
    assert upd.json()["apify_token_masked"] == "apify_...abcd"
    assert "APIFY_API_TOKEN=apify_api_1234567890abcd" in env_file.read_text(encoding="utf-8")

    ov2 = client.get("/api/overview?provider=apify").json()
    assert ov2["limits"]["apify_configured"] is True
    assert ov2["limits"]["max_profiles_per_day"] == 40

    q_acc = client.get("/api/quota?provider=account").json()
    assert q_acc["daily_limit"] == 20

    # Regression test: start -> overview -> stop must NEVER deadlock (RLock)
    st_start = client.post("/api/worker/start", json={"provider": "mock"})
    assert st_start.status_code == 200
    assert st_start.json()["running"] is True
    ov_running = client.get("/api/overview?provider=mock")
    assert ov_running.status_code == 200
    st_stop = client.post("/api/worker/stop")
    assert st_stop.status_code == 200

    db.dispose()


def test_account_provider_safety_and_dom_parser(tmp_path: Path):
    from src.providers.account_provider import (
        AccountProfileProvider,
        _normalize_dom_payload,
        check_url_for_auth_or_checkpoint,
    )

    settings = _make_settings(tmp_path / "acc.db", provider="account")
    provider = AccountProfileProvider(settings)

    # Without session file, check_quota must block cleanly
    q = provider.check_quota()
    assert q.can_spend is False
    with pytest.raises(QuotaExceededError):
        provider.fetch_profiles(["https://www.linkedin.com/in/alguem"])

    # Checkpoint & authwall detection
    assert check_url_for_auth_or_checkpoint("https://www.linkedin.com/checkpoint/challenge/123") == "/checkpoint"
    assert check_url_for_auth_or_checkpoint("https://www.linkedin.com/authwall") == "/authwall"
    assert check_url_for_auth_or_checkpoint("https://www.linkedin.com/in/joao-silva") is None

    # DOM payload normalizer
    norm = _normalize_dom_payload(
        {
            "fullName": "Mariana Lima",
            "headline": "Product Manager",
            "location": "Curitiba, PR",
            "about": "Especialista em produtos B2B.",
            "experiences": [
                {
                    "title": "Senior PM",
                    "company": "FinTech BR · Tempo integral",
                    "dates": "Jan 2023 - o momento · 2 anos",
                    "location": "Remoto",
                }
            ],
            "educations": [{"school": "UFPR", "degree": "Administracao", "dates": "2015 - 2019"}],
            "skills": ["Product Discovery", "SQL"],
        },
        "https://www.linkedin.com/in/mariana-lima",
        "mariana-lima",
    )
    assert norm.full_name == "Mariana Lima"
    assert norm.current_company == "FinTech BR"
    assert norm.current_role == "Senior PM"
    assert norm.experiences[0].is_current is True
    assert norm.educations[0].school_name == "UFPR"
    assert "SQL" in norm.skills


def test_autonomous_discovery_and_campaigns(tmp_path: Path):
    from fastapi.testclient import TestClient
    from src.discovery import build_google_search_query, discover_via_apify_google
    from src.repository import create_campaign
    from src.web_app import create_app

    q = build_google_search_query("Desenvolvedor Python", "Sao Paulo", "SaaS")
    assert 'site:linkedin.com/in/' in q
    assert '"Desenvolvedor Python"' in q
    assert '"Sao Paulo"' in q

    # Test Apify Google Search discovery mocked
    settings = _make_settings(tmp_path / "disc.db", provider="apify")

    def google_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/users/me/limits"):
            return httpx.Response(
                200,
                json={"data": {"limits": {"maxMonthlyUsageUsd": 5.0}, "current": {"monthlyUsageUsd": 0.10}}},
            )
        if "apify~google-search-scraper" in request.url.path:
            return httpx.Response(
                200,
                json=[
                    {
                        "organicResults": [
                            {"url": "https://br.linkedin.com/in/dev-python-sp-1/?trk=foo"},
                            {"url": "https://www.linkedin.com/in/dev-python-sp-2"},
                            {"url": "https://www.linkedin.com/company/not-a-person"},
                        ]
                    }
                ],
            )
        return httpx.Response(404)

    mock_client = httpx.Client(base_url="https://api.apify.com/v2", transport=httpx.MockTransport(google_handler))
    urls, _ = discover_via_apify_google(
        settings,
        keywords="Desenvolvedor Python",
        location="Sao Paulo",
        max_pages=1,
        client=mock_client,
    )
    assert urls == [
        "https://www.linkedin.com/in/dev-python-sp-1",
        "https://www.linkedin.com/in/dev-python-sp-2",
    ]

    # Test autonomous Worker 24/7 with empty queue + active campaign (mock mode)
    settings_mock = _make_settings(tmp_path / "auto.db", provider="mock", batch_size=3)
    db = Database(settings_mock.resolved_database_url())
    db.create_tables()
    with db.session() as s:
        create_campaign(s, keywords="CTO Fintech", location="Brasil", max_pages=2)

    worker = PipelineWorker(db, MockProfileProvider(), settings_mock)
    res = worker.run_once()
    assert res.status == "completed"
    assert res.collected == 3

    with db.session() as s:
        st = get_stats(s, provider="mock")
        assert st["profiles"] == 3
        assert st["queue"]["pending"] == 2  # 5 discovered, 3 collected in first batch, 2 waiting!

    # Test Campaign REST endpoints
    env_file = tmp_path / ".env"
    env_file.write_text("PROVIDER=mock\n", encoding="utf-8")
    app = create_app(env_file=env_file, db_override=db)
    client = TestClient(app)

    created = client.post(
        "/api/campaigns",
        json={"keywords": "Product Manager", "location": "Curitiba", "discover_now": True, "provider": "mock"},
    )
    assert created.status_code == 200
    camp_id = created.json()["campaign"]["id"]
    assert created.json()["discovery"]["urls_enqueued"] == 5

    listed = client.get("/api/campaigns").json()
    assert listed["count"] == 2

    toggled = client.post(f"/api/campaigns/{camp_id}/toggle", json={"enabled": False})
    assert toggled.status_code == 200 and toggled.json()["enabled"] is False

    deleted = client.delete(f"/api/campaigns/{camp_id}")
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True

    db.dispose()


def test_multi_api_pool_failover_and_round_robin(tmp_path: Path):
    from src.providers import BrightDataProfileProvider, MultiApiPoolProvider, PeopleDataLabsProvider
    from src.discovery import discover_via_serper

    settings = _make_settings(
        tmp_path / "pool.db",
        brightdata_api_key="bd_key",
        pdl_api_key="pdl_key",
        serper_api_key="serper_key",
    )

    # Provider 1 hits QuotaExceeded (HTTP 402), Pool must automatically fail over to Provider 2!
    bd_client = httpx.Client(
        base_url=BrightDataProfileProvider.BASE_URL,
        transport=httpx.MockTransport(lambda req: httpx.Response(402, text="quota")),
    )
    pdl_client = httpx.Client(
        base_url=PeopleDataLabsProvider.BASE_URL,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "data": {
                        "full_name": "Bruno Neo4j",
                        "job_title": "Graph Architect",
                        "job_company_name": "Tech BR",
                        "location_country": "Brazil",
                        "skills": ["neo4j", "cypher"],
                    }
                },
            )
        ),
    )

    pool = MultiApiPoolProvider(
        settings,
        providers_override=[
            BrightDataProfileProvider(settings, client=bd_client),
            PeopleDataLabsProvider(settings, client=pdl_client),
        ],
    )
    res = pool.fetch_profiles(["https://www.linkedin.com/in/bruno-neo4j"])
    assert len(res.profiles) == 1
    assert res.profiles[0].full_name == "Bruno Neo4j"
    assert res.profiles[0].source == "pdl"

    # Test Serper BR discovery mocked
    serper_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "organic": [
                        {"link": "https://br.linkedin.com/in/dev-neo4j-br"},
                        {"link": "https://br.linkedin.com/company/ignore"},
                    ]
                },
            )
        )
    )
    found = discover_via_serper(settings, keywords="Neo4j", country_code="br", client=serper_client)
    assert found == ["https://www.linkedin.com/in/dev-neo4j-br"]

def test_campaign_stops_at_max_pages(tmp_path: Path) -> None:
    db_path = tmp_path / "camp.db"
    db = Database(f"sqlite:///{db_path.as_posix()}")
    db.create_tables()
    settings = _make_settings(db_path, provider="mock")
    with db.session() as session:
        camp = create_campaign(session, keywords="Neo4j", location=None, max_pages=1)
        camp_id = camp.id
    with db.session() as session:
        session.get(SearchCampaign, camp_id).pages_fetched = 1

    result = run_campaign_discovery(db, settings, provider_name="mock", campaign_id=camp_id)

    assert result is not None
    assert result.pages_run == 0
    assert result.urls_found == 0
    assert "esgotado" in result.message

def test_exhausted_campaign_creates_a_new_term(tmp_path: Path) -> None:
    db_path = tmp_path / "expand.db"
    db = Database(f"sqlite:///{db_path.as_posix()}")
    db.create_tables()
    settings = _make_settings(db_path, provider="mock")
    with db.session() as session:
        camp = create_campaign(session, keywords="Neo4j", location=None, max_pages=1)
        camp_id = camp.id
    with db.session() as session:
        session.get(SearchCampaign, camp_id).pages_fetched = 1

    first = run_campaign_discovery(db, settings, provider_name="mock", campaign_id=camp_id)
    second = run_campaign_discovery(db, settings, provider_name="mock", campaign_id=camp_id)

    assert "Novo alvo criado: 'Neo4j developer'" in first.message
    assert "Novo alvo criado: 'Neo4j engineer'" in second.message

    with db.session() as session:
        keywords = {c.keywords for c in session.query(SearchCampaign).all()}
    assert {"Neo4j", "Neo4j developer", "Neo4j engineer"} <= keywords

def test_expands_a_new_term_when_every_campaign_is_exhausted(tmp_path: Path) -> None:
    db_path = tmp_path / "expand_any.db"
    db = Database(f"sqlite:///{db_path.as_posix()}")
    db.create_tables()
    settings = _make_settings(db_path, provider="mock")
    with db.session() as session:
        camp = create_campaign(session, keywords="Neo4j", location=None, max_pages=1)
        camp_id = camp.id
    with db.session() as session:
        session.get(SearchCampaign, camp_id).pages_fetched = 1

    result = run_campaign_discovery(db, settings, provider_name="mock")

    assert result is not None
    assert "novo alvo criado: 'Neo4j developer'" in result.message
    with db.session() as session:
        keywords = {c.keywords for c in session.query(SearchCampaign).all()}
    assert "Neo4j developer" in keywords

def test_next_graph_root_keeps_the_neo4j_focus(tmp_path: Path) -> None:
    db_path = tmp_path / "focus.db"
    db = Database(f"sqlite:///{db_path.as_posix()}")
    db.create_tables()
    with db.session() as session:
        create_campaign(session, keywords="Neo4j", tags="auto:Neo4j")

    first = _next_graph_root(db)
    second = _next_graph_root(db)

    assert first == "Cypher"
    assert second == "Graph Database"


def test_upsert_is_idempotent_with_accented_skills(tmp_path: Path) -> None:
    db = Database(f"sqlite:///{(tmp_path / 'skills.db').as_posix()}")
    db.create_tables()
    raw = {
        "linkedinUrl": "https://www.linkedin.com/in/etica-teste",
        "fullName": "Etica Teste",
        "skills": ["\u00c9tica", "\u00e9tica", "\u00c9TICA"],
    }

    with db.session() as session:
        upsert_profile(session, normalize_profile_payload(raw, source="import"))
    with db.session() as session:
        upsert_profile(session, normalize_profile_payload(raw, source="import"))

    with db.session() as session:
        assert session.query(Skill).count() == 1
