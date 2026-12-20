import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_readiness_session_factory,
    get_redis_client,
    get_vector_search_service,
)
from app.core.exceptions import (
    CollectionValidationError,
    RateLimiterUnavailableError,
    StorageError,
)
from app.core.metrics import create_metrics
from app.core.redis import DEFAULT_REDIS_URL, get_redis_url
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.security.models import AuthenticatedTenant
from app.services.rate_limit_service import (
    USAGE_RETENTION_SECONDS,
    RateLimitConfig,
    RateLimitService,
    classify_route_category,
)
from app.services.search_service import VectorSearchService
from app.services.usage_service import UsageService
from scripts.bootstrap_tenant import bootstrap_tenant, issue_api_key_for_tenant
from tests.isolation import (
    create_isolated_test_app,
    create_test_redis_client,
    get_validated_test_database_url,
    get_validated_test_redis_url,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_rl_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for rate-limiting API tests."""
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_db_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_db_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def pg_rl_session_factory(pg_rl_engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_rl_engine)


@pytest.fixture(autouse=True)
def clean_rl_pg_tables(pg_rl_engine: Engine) -> None:
    """Truncate PostgreSQL tables between rate-limiting tests."""
    with pg_rl_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def redis_test_prefix(test_redis_prefix: str) -> str:
    """Alias per-test isolated Redis prefix with automatic UNLINK cleanup."""
    return test_redis_prefix


def _wire_rl_app(
    pg_rl_session_factory: sessionmaker[Session],
    *,
    config: RateLimitConfig | None = None,
    key_prefix: str,
    redis_url: str | None = None,
) -> FastAPI:
    metrics = create_metrics(CollectorRegistry())
    application = create_isolated_test_app(
        metrics=metrics,
        redis_url=redis_url or get_validated_test_redis_url(),
        rate_limit_config=config,
        rate_limit_key_prefix=key_prefix,
    )

    def _override_get_db() -> Iterator[Session]:
        session = pg_rl_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_rl_session_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_rl_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(pg_rl_session_factory)
    )
    return application


def test_rate_limit_config_env_validation_and_route_classification(monkeypatch):
    defaults = RateLimitConfig()
    assert defaults.tenant_capacity == 300
    assert defaults.tenant_refill_rate == 5.0
    assert defaults.api_key_capacity == 120
    assert defaults.api_key_refill_rate == 2.0
    assert defaults.tenant_search_capacity == 60
    assert defaults.tenant_search_refill_rate == 1.0
    assert defaults.api_key_search_capacity == 30
    assert defaults.api_key_search_refill_rate == 0.5

    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
    monkeypatch.setenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", "true")
    monkeypatch.delenv("VECTORFORGE_REDIS_URL", raising=False)
    assert get_redis_url() == DEFAULT_REDIS_URL
    monkeypatch.delenv("VECTORFORGE_ENVIRONMENT", raising=False)
    monkeypatch.delenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", raising=False)

    monkeypatch.setenv("VECTORFORGE_RATE_LIMIT_TENANT_CAPACITY", "10")
    monkeypatch.setenv("VECTORFORGE_RATE_LIMIT_KEY_SEARCH_REFILL", "0.25")
    custom = RateLimitConfig.from_env()
    assert custom.tenant_capacity == 10
    assert custom.api_key_search_refill_rate == 0.25

    monkeypatch.setenv("VECTORFORGE_RATE_LIMIT_TENANT_CAPACITY", "0")
    with pytest.raises(ValueError, match="positive integer"):
        RateLimitConfig.from_env()

    monkeypatch.setenv("VECTORFORGE_RATE_LIMIT_TENANT_CAPACITY", "not-int")
    with pytest.raises(ValueError, match="positive integer"):
        RateLimitConfig.from_env()
    monkeypatch.delenv("VECTORFORGE_RATE_LIMIT_TENANT_CAPACITY")

    monkeypatch.setenv("VECTORFORGE_RATE_LIMIT_KEY_SEARCH_REFILL", "-1.0")
    with pytest.raises(ValueError, match="positive finite number"):
        RateLimitConfig.from_env()
    monkeypatch.delenv("VECTORFORGE_RATE_LIMIT_KEY_SEARCH_REFILL")

    with pytest.raises(ValueError):
        RateLimitConfig(tenant_capacity=True)  # type: ignore[arg-type]

    monkeypatch.setenv("BAD_REDIS_URL", "http://127.0.0.1:6380")
    with pytest.raises(RateLimiterUnavailableError):
        get_redis_url("BAD_REDIS_URL")

    assert classify_route_category("/collections") == "collections"
    assert classify_route_category("/collections/{collection_name}") == "collections"
    assert (
        classify_route_category("/collections/{collection_name}/vectors")
        == "vectors"
    )
    assert (
        classify_route_category("/collections/{collection_name}/vectors/batch")
        == "vectors"
    )
    assert (
        classify_route_category(
            "/collections/{collection_name}/vectors/{vector_id}"
        )
        == "vectors"
    )
    assert (
        classify_route_category("/collections/{collection_name}/search")
        == "search"
    )
    assert classify_route_category("/unknown") == "other"


def test_token_bucket_refill_no_partial_deduction_and_distributed_workers(
    redis_test_prefix: str,
):
    async def _run() -> None:
        worker_1 = create_test_redis_client()
        worker_2 = create_test_redis_client()
        try:
            config = RateLimitConfig(
                tenant_capacity=10,
                tenant_refill_rate=5.0,
                api_key_capacity=10,
                api_key_refill_rate=5.0,
                tenant_search_capacity=5,
                tenant_search_refill_rate=1.0,
                api_key_search_capacity=2,
                api_key_search_refill_rate=2.0,
            )
            svc_1 = RateLimitService(
                worker_1, config=config, key_prefix=redis_test_prefix
            )
            svc_2 = RateLimitService(
                worker_2, config=config, key_prefix=redis_test_prefix
            )
            usage = UsageService(worker_1, key_prefix=redis_test_prefix)

            tenant_id = uuid.uuid4()
            key_1 = AuthenticatedTenant(tenant_id, "t-dist", uuid.uuid4())
            key_2 = AuthenticatedTenant(tenant_id, "t-dist", uuid.uuid4())

            # Consume search burst=2 across two separate Redis clients/workers
            d1 = await svc_1.check_and_consume(key_1, "search")
            d2 = await svc_2.check_and_consume(key_1, "search")
            assert d1.allowed is True and d1.remaining == 1
            assert d2.allowed is True and d2.remaining == 0

            # 3rd search is denied by search_api_key without consuming tenant or overall buckets!
            d3 = await svc_1.check_and_consume(key_1, "search")
            assert d3.allowed is False
            assert d3.rejected_scope == "search_api_key"
            assert d3.retry_after >= 1
            assert d3.remaining == 0

            # Verify no partial deduction:
            # key_1 overall bucket still has 8 tokens (10 - 2), NOT 7
            # tenant search bucket still has 3 tokens (5 - 2), NOT 2
            non_search = await svc_1.check_and_consume(key_1, "collections")
            assert non_search.allowed is True
            assert non_search.remaining == 7  # 8 -> 7

            other_key_search = await svc_2.check_and_consume(key_2, "search")
            assert other_key_search.allowed is True

            # Wait 0.6s for key_1 search bucket (2 tokens/s -> >= 1.0 token refilled)
            await asyncio.sleep(0.6)
            refilled = await svc_1.check_and_consume(key_1, "search")
            assert refilled.allowed is True

            # Verify usage totals across tenant and keys
            tenant_summary = await usage.get_tenant_usage(tenant_id)
            key_1_summary = await usage.get_api_key_usage(key_1.api_key_id)
            assert key_1_summary.attempted == 5
            assert key_1_summary.permitted == 4
            assert key_1_summary.rejected == 1
            assert key_1_summary.by_category["search"].attempted == 4
            assert key_1_summary.by_category["search"].permitted == 3
            assert key_1_summary.by_category["search"].rejected == 1
            assert key_1_summary.by_category["collections"].permitted == 1

            assert tenant_summary.attempted == 6
            assert tenant_summary.permitted == 5
            assert tenant_summary.rejected == 1

            # Verify 35-day TTL on daily usage keys
            today = datetime.now(UTC).strftime("%Y-%m-%d")
            t_ttl = await worker_1.ttl(
                f"{redis_test_prefix}:usage:tenant:{tenant_id}:{today}"
            )
            k_ttl = await worker_1.ttl(
                f"{redis_test_prefix}:usage:key:{key_1.api_key_id}:{today}"
            )
            assert (USAGE_RETENTION_SECONDS - 60) <= t_ttl <= USAGE_RETENTION_SECONDS
            assert (USAGE_RETENTION_SECONDS - 60) <= k_ttl <= USAGE_RETENTION_SECONDS
        finally:
            await worker_1.aclose()
            await worker_2.aclose()

    asyncio.run(_run())


def test_http_rate_limit_429_headers_search_separation_and_tenant_isolation(
    pg_rl_session_factory: sessionmaker[Session],
    redis_test_prefix: str,
):
    config = RateLimitConfig(
        tenant_capacity=6,
        tenant_refill_rate=0.1,
        api_key_capacity=4,
        api_key_refill_rate=0.1,
        tenant_search_capacity=4,
        tenant_search_refill_rate=0.1,
        api_key_search_capacity=2,
        api_key_search_refill_rate=0.1,
    )
    application = _wire_rl_app(
        pg_rl_session_factory,
        config=config,
        key_prefix=redis_test_prefix,
    )
    tenant_a, key_a1 = bootstrap_tenant(
        "rl-tenant-a", "a-key-1", session_factory=pg_rl_session_factory
    )
    _, key_a2 = issue_api_key_for_tenant(
        "rl-tenant-a", "a-key-2", session_factory=pg_rl_session_factory
    )
    tenant_b, key_b1 = bootstrap_tenant(
        "rl-tenant-b", "b-key-1", session_factory=pg_rl_session_factory
    )
    hdr_a1 = {"Authorization": f"Bearer {key_a1.full_key}"}
    hdr_a2 = {"Authorization": f"Bearer {key_a2.full_key}"}
    hdr_b1 = {"Authorization": f"Bearer {key_b1.full_key}"}

    try:
        with TestClient(application) as client:
            # Seed collection for Tenant A (1 overall token on a1)
            assert (
                client.post(
                    "/collections",
                    json={"name": "docs", "dimension": 2},
                    headers=hdr_a1,
                ).status_code
                == 201
            )
            assert (
                client.post(
                    "/collections/docs/vectors",
                    json={"vector_id": "v1", "values": [1.0, 0.0]},
                    headers=hdr_a1,
                ).status_code
                == 201
            )

            # 2 searches succeed on a1 -> exhausts api_key_search_capacity=2
            for _ in range(2):
                s_ok = client.post(
                    "/collections/docs/search",
                    json={"query": [1.0, 0.0], "k": 1},
                    headers=hdr_a1,
                )
                assert s_ok.status_code == 200
                assert "X-RateLimit-Limit" in s_ok.headers
                assert "X-RateLimit-Remaining" in s_ok.headers
                assert "X-RateLimit-Reset" in s_ok.headers

            # 3rd search on a1 -> 429 (even if client tries spoofing tenant_b's ID!)
            s_429 = client.post(
                f"/collections/docs/search?tenant_id={tenant_b.id}",
                json={"query": [1.0, 0.0], "k": 1, "tenant_id": str(tenant_b.id)},
                headers={**hdr_a1, "X-Tenant-ID": str(tenant_b.id)},
            )
            assert s_429.status_code == 429
            assert s_429.json() == {"detail": "Rate limit exceeded"}
            assert int(s_429.headers["Retry-After"]) >= 1
            assert int(s_429.headers["X-RateLimit-Limit"]) == 2
            assert s_429.headers["X-RateLimit-Remaining"] == "0"
            assert int(s_429.headers["X-RateLimit-Reset"]) > 0
            assert str(tenant_a.id) not in s_429.text
            assert str(tenant_b.id) not in s_429.text
            assert key_a1.full_key not in s_429.text
            assert redis_test_prefix not in s_429.text

            # Key a1 exhausted overall capacity=4 -> 5th request (GET /collections) -> 429
            # Wait: search #1 & #2 + create + add_vec consumed all 4 overall tokens on a1!
            overall_429 = client.get("/collections", headers=hdr_a1)
            assert overall_429.status_code == 429

            # Key a2 of SAME Tenant A has independent key bucket, still has 2 tenant tokens left
            assert client.get("/collections", headers=hdr_a2).status_code == 200
            assert client.get("/collections", headers=hdr_a2).status_code == 200
            # Now Tenant A overall capacity=6 is exhausted -> a2 also hits 429!
            tenant_429 = client.get("/collections", headers=hdr_a2)
            assert tenant_429.status_code == 429

            # Tenant B is completely unaffected!
            assert (
                client.post(
                    "/collections",
                    json={"name": "b_docs", "dimension": 2},
                    headers=hdr_b1,
                ).status_code
                == 201
            )

            # Invalid/revoked credentials return 401 before touching rate limits
            assert (
                client.get(
                    "/collections",
                    headers={"Authorization": "Bearer bad-token"},
                ).status_code
                == 401
            )

            # Health & metrics remain un-rate-limited
            for _ in range(10):
                assert client.get("/health").status_code == 200
                assert client.get("/health/ready").status_code == 200
            metrics_resp = client.get("/metrics")
            assert metrics_resp.status_code == 200

            metrics_text = metrics_resp.text
            assert "vectorforge_rate_limit_rejections_total" in metrics_text
            assert 'scope="search_api_key"' in metrics_text
            assert 'route_category="search"' in metrics_text
            assert 'scope="tenant"' in metrics_text
            assert str(tenant_a.id) not in metrics_text
            assert str(tenant_b.id) not in metrics_text
            assert redis_test_prefix not in metrics_text
    finally:
        application.dependency_overrides.clear()

    # Confirm UsageService isolation & zero secret leakage in Redis hashes
    async def _check_usage() -> None:
        redis_client = create_test_redis_client()
        try:
            usage = UsageService(redis_client, key_prefix=redis_test_prefix)
            ua = await usage.get_tenant_usage(tenant_a.id)
            ub = await usage.get_tenant_usage(tenant_b.id)
            assert ua.permitted == 6
            assert ua.rejected == 3
            assert ub.attempted == 1
            assert ub.permitted == 1
            assert ub.rejected == 0

            with pytest.raises(CollectionValidationError):
                await usage.get_tenant_usage("bad")  # type: ignore[arg-type]
            with pytest.raises(CollectionValidationError):
                await usage.get_api_key_usage(tenant_a.id, day="2026-01-01")  # type: ignore[arg-type]
            assert (await usage.get_tenant_usage(tenant_b.id, day=date(2020, 1, 1))).attempted == 0
        finally:
            await redis_client.aclose()

    asyncio.run(_check_usage())


def test_redis_unavailability_fails_closed_with_503_and_recovers(
    pg_rl_session_factory: sessionmaker[Session],
    redis_test_prefix: str,
):
    application = _wire_rl_app(
        pg_rl_session_factory,
        key_prefix=redis_test_prefix,
        redis_url="redis://127.0.0.1:59998/1",
    )
    _, issued = bootstrap_tenant(
        "outage-ws", "k1", session_factory=pg_rl_session_factory
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    try:
        with TestClient(application) as client:
            # Protected route fails closed with 503 and hides Redis URL/driver info
            resp_503 = client.get("/collections", headers=auth_headers)
            assert resp_503.status_code == 503
            assert resp_503.json() == {
                "detail": "Rate limiting service is unavailable"
            }
            assert "59998" not in resp_503.text
            assert "redis://" not in resp_503.text

            # Public health & metrics stay operational
            assert client.get("/health").status_code == 200
            assert client.get("/metrics").status_code == 200

            # Simulate Redis recovery via live client closed on TestClient loop
            live_client = create_test_redis_client()
            application.dependency_overrides[get_redis_client] = lambda: (
                live_client
            )
            try:
                recovered = client.get("/collections", headers=auth_headers)
                assert recovered.status_code == 200
            finally:
                assert client.portal is not None
                client.portal.call(live_client.aclose)
    finally:
        application.dependency_overrides.clear()

    # Check UsageService storage error translation when Redis errors
    async def _check_usage_error() -> None:
        bad_redis = create_test_redis_client("redis://127.0.0.1:59998/1")
        usage = UsageService(bad_redis, key_prefix=redis_test_prefix)
        try:
            with pytest.raises(StorageError):
                await usage.get_tenant_usage(uuid.uuid4())
            with pytest.raises(StorageError):
                await usage.get_api_key_usage(uuid.uuid4())
        finally:
            await bad_redis.aclose()

    asyncio.run(_check_usage_error())


def test_concurrent_http_burst_and_redis_pool_lifecycle(
    pg_rl_session_factory: sessionmaker[Session],
    redis_test_prefix: str,
):
    # Repeated app creations do not eagerly open or duplicate pools
    apps = [create_isolated_test_app() for _ in range(4)]
    assert all(getattr(a.state, "redis", None) is None for a in apps)

    config = RateLimitConfig(
        tenant_capacity=20,
        tenant_refill_rate=0.1,
        api_key_capacity=5,
        api_key_refill_rate=0.05,
        tenant_search_capacity=20,
        tenant_search_refill_rate=0.1,
        api_key_search_capacity=20,
        api_key_search_refill_rate=0.1,
    )
    application = _wire_rl_app(
        pg_rl_session_factory,
        config=config,
        key_prefix=redis_test_prefix,
    )
    _, issued = bootstrap_tenant(
        "conc-rl-ws", "conc-key", session_factory=pg_rl_session_factory
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    # Verify same pool reused inside lifespan and closed on shutdown
    seen_pools: list[object] = []
    with TestClient(application) as client:
        assert client.get("/collections", headers=auth_headers).status_code == 200
        seen_pools.append(application.state.redis.connection_pool)
        assert client.get("/collections", headers=auth_headers).status_code == 200
        seen_pools.append(application.state.redis.connection_pool)
        assert seen_pools[0] is seen_pools[1]
    assert application.state.redis is None

    # Fire 10 concurrent HTTP requests against remaining capacity=3 (5 - 2 = 3)
    async def _burst() -> list[httpx.Response]:
        redis_client = create_test_redis_client()
        application.dependency_overrides[get_redis_client] = lambda: (
            redis_client
        )
        try:
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as async_client:
                tasks = [
                    async_client.get("/collections", headers=auth_headers)
                    for _ in range(10)
                ]
                return await asyncio.gather(*tasks)
        finally:
            application.dependency_overrides.pop(get_redis_client, None)
            await redis_client.aclose()

    try:
        responses = asyncio.run(_burst())
    finally:
        application.dependency_overrides.clear()

    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 3
    assert statuses.count(429) == 7

    # Also verify direct ConnectionError handling in RateLimitService
    async def _check_conn_err() -> None:
        class _BrokenRedis:
            def register_script(self, _script: str):
                async def _fail(**_kwargs):
                    raise RedisConnectionError("redis down")

                return _fail

        broken_svc = RateLimitService(_BrokenRedis())  # type: ignore[arg-type]
        with pytest.raises(RateLimiterUnavailableError):
            await broken_svc.check_and_consume(
                AuthenticatedTenant(uuid.uuid4(), "t", uuid.uuid4()),
                "collections",
            )

    asyncio.run(_check_conn_err())
