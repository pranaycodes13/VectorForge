import asyncio
import logging
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_readiness_session_factory,
    get_vector_search_service,
)
from app.core.metrics import create_metrics
from app.database.models import ApiKeyRecord, TenantRecord
from app.database.session import create_db_engine, create_session_factory
from app.security.api_keys import generate_api_key
from app.services.pre_auth_rate_limit_service import (
    PreAuthRateLimitConfig,
    hash_client_ip,
    validate_preauth_ip_hash_secret,
)
from app.services.rate_limit_service import RateLimitConfig
from app.services.search_service import VectorSearchService
from app.services.usage_service import UsageService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import (
    create_test_redis_client,
    get_validated_test_database_url,
    get_validated_test_redis_url,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_TEST_IP_SECRET = "test-only-preauth-hmac-secret-at-least-32-bytes"


@pytest.fixture(scope="module")
def pg_preauth_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for pre-auth rate-limit tests."""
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
def pg_preauth_session_factory(
    pg_preauth_engine: Engine,
) -> sessionmaker[Session]:
    return create_session_factory(pg_preauth_engine)


@pytest.fixture(autouse=True)
def clean_preauth_tables(pg_preauth_engine: Engine) -> None:
    with pg_preauth_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


def _wire_app(
    isolated_app_factory,
    session_factory: sessionmaker[Session],
    *,
    pre_auth_config: PreAuthRateLimitConfig,
    rate_limit_config: RateLimitConfig | None = None,
    trusted_proxy_cidrs: tuple[str, ...] = (),
    redis_url: str | None = None,
    auth_calls: list[int] | None = None,
) -> FastAPI:
    metrics = create_metrics(CollectorRegistry())

    def _counting_auth_factory() -> Session:
        if auth_calls is not None:
            auth_calls.append(1)
        return session_factory()

    kwargs: dict[str, object] = {
        "metrics": metrics,
        "pre_auth_rate_limit_config": pre_auth_config,
        "pre_auth_ip_hash_secret": _TEST_IP_SECRET,
        "trusted_proxy_cidrs": trusted_proxy_cidrs,
    }
    if rate_limit_config is not None:
        kwargs["rate_limit_config"] = rate_limit_config
    if redis_url is not None:
        kwargs["redis_url"] = redis_url

    application = isolated_app_factory(**kwargs)

    def _override_get_db() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        _counting_auth_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(session_factory)
    )
    return application


class TestPreAuthRateLimiting:
    def test_a_invalid_api_key_flood_blocks_before_postgres_lookup(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
    ) -> None:
        auth_calls: list[int] = []
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=3, refill_rate=0.05
            ),
            auth_calls=auth_calls,
        )
        fake_valid_key = generate_api_key().full_key

        with TestClient(application) as client:
            for _ in range(3):
                resp = client.get(
                    "/collections",
                    headers={"Authorization": f"Bearer {fake_valid_key}"},
                )
                assert resp.status_code == 401
            assert len(auth_calls) == 3

            for _ in range(2):
                blocked = client.get(
                    "/collections",
                    headers={"Authorization": f"Bearer {fake_valid_key}"},
                )
                assert blocked.status_code == 429
                assert blocked.json() == {"detail": "Rate limit exceeded"}
                assert int(blocked.headers["Retry-After"]) >= 1
                assert blocked.headers["X-RateLimit-Limit"] == "3"
                assert blocked.headers["X-RateLimit-Remaining"] == "0"

            # Rejected requests never reached PostgreSQL auth.
            assert len(auth_calls) == 3
            assert client.get("/health").status_code == 200
            assert client.get("/health/ready").status_code == 200

        with pg_preauth_session_factory() as session:
            assert session.execute(select(TenantRecord)).all() == []
            assert session.execute(select(ApiKeyRecord)).all() == []

    def test_b_missing_and_malformed_credentials_cannot_bypass_limiter(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
    ) -> None:
        auth_calls: list[int] = []
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=2, refill_rate=0.05
            ),
            auth_calls=auth_calls,
        )

        with TestClient(application) as client:
            missing = client.get("/collections")
            assert missing.status_code == 401
            assert len(auth_calls) == 0
            malformed = client.get(
                "/collections",
                headers={"Authorization": "Bearer not-a-valid-key"},
            )
            assert malformed.status_code == 401
            assert len(auth_calls) == 1

            assert client.get("/collections").status_code == 429
            assert (
                client.get(
                    "/collections",
                    headers={"Authorization": "Bearer not-a-valid-key"},
                ).status_code
                == 429
            )
            assert len(auth_calls) == 1

    def test_c_independent_client_ip_buckets_without_raw_ip_keys(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
        test_redis_prefix: str,
    ) -> None:
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=2, refill_rate=0.05
            ),
        )
        ip_a = "203.0.113.10"
        ip_b = "203.0.113.11"

        async def _exercise() -> list[str]:
            async with (
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(
                        app=application, client=(ip_a, 50001)
                    ),
                    base_url="http://testserver",
                ) as client_a,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(
                        app=application, client=(ip_b, 50002)
                    ),
                    base_url="http://testserver",
                ) as client_b,
            ):
                assert (await client_a.get("/collections")).status_code == 401
                assert (await client_a.get("/collections")).status_code == 401
                assert (await client_a.get("/collections")).status_code == 429

                # Distinct client IP retains an independent bucket.
                assert (await client_b.get("/collections")).status_code == 401
                assert (await client_b.get("/collections")).status_code == 401
                assert (await client_b.get("/collections")).status_code == 429

            redis_client = create_test_redis_client(get_validated_test_redis_url())
            try:
                keys = [
                    key
                    async for key in redis_client.scan_iter(
                        match=f"{test_redis_prefix}:*"
                    )
                ]
            finally:
                await redis_client.aclose()
                if application.state.redis is not None:
                    await application.state.redis.aclose()
                    application.state.redis = None
            return keys

        keys = asyncio.run(_exercise())

        secret_bytes = validate_preauth_ip_hash_secret(_TEST_IP_SECRET)
        expected_a = f"{test_redis_prefix}:preauth:ip:{hash_client_ip(ip_a, secret_bytes)}"
        expected_b = f"{test_redis_prefix}:preauth:ip:{hash_client_ip(ip_b, secret_bytes)}"
        assert set(keys) == {expected_a, expected_b}
        for key in keys:
            assert ip_a not in key
            assert ip_b not in key

    def test_d_forwarded_header_spoofing_and_trusted_proxy_handling(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
    ) -> None:
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=2, refill_rate=0.05
            ),
            trusted_proxy_cidrs=("172.28.0.0/24",),
        )

        async def _exercise() -> None:
            # Untrusted peer cannot rotate rate-limit identity via X-Forwarded-For.
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(
                    app=application, client=("198.51.100.77", 51000)
                ),
                base_url="http://testserver",
            ) as untrusted_client:
                assert (
                    await untrusted_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "1.1.1.1"},
                    )
                ).status_code == 401
                assert (
                    await untrusted_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "1.1.1.2"},
                    )
                ).status_code == 401
                assert (
                    await untrusted_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "1.1.1.3"},
                    )
                ).status_code == 429

            # Trusted proxy uses rightmost untrusted hop (ignoring leftmost spoofed entry).
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(
                    app=application, client=("172.28.0.5", 44300)
                ),
                base_url="http://testserver",
            ) as proxy_client:
                assert (
                    await proxy_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "8.8.8.8, 198.51.100.55"},
                    )
                ).status_code == 401
                assert (
                    await proxy_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "9.9.9.9, 198.51.100.55"},
                    )
                ).status_code == 401
                assert (
                    await proxy_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "198.51.100.55"},
                    )
                ).status_code == 429

                # Different client behind the same proxy still gets its own bucket.
                assert (
                    await proxy_client.get(
                        "/collections",
                        headers={"X-Forwarded-For": "198.51.100.56"},
                    )
                ).status_code == 401

                # Invalid Host header still fails with 400 at TrustedHostMiddleware first.
                assert (
                    await proxy_client.get(
                        "/collections",
                        headers={"Host": "evil.example.com"},
                    )
                ).status_code == 400

        async def _exercise_and_cleanup() -> None:
            try:
                await _exercise()
            finally:
                if application.state.redis is not None:
                    await application.state.redis.aclose()
                    application.state.redis = None

        asyncio.run(_exercise_and_cleanup())

    def test_e_redis_outage_fails_closed_before_postgres_lookup(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
    ) -> None:
        auth_calls: list[int] = []
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=5, refill_rate=1.0
            ),
            redis_url="redis://127.0.0.1:59992/1",
            auth_calls=auth_calls,
        )
        _tenant, issued = bootstrap_tenant(
            "preauth-outage-ws",
            "k1",
            session_factory=pg_preauth_session_factory,
        )

        with TestClient(application) as client:
            resp = client.get(
                "/collections",
                headers={"Authorization": f"Bearer {issued.full_key}"},
            )
            assert resp.status_code == 503
            assert resp.json() == {
                "detail": "Rate limiting service is unavailable"
            }
            assert "59992" not in resp.text
            assert len(auth_calls) == 0
            assert client.get("/health").status_code == 200

    def test_f_and_g_tenant_coexistence_and_strict_privacy(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
        test_redis_prefix: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=4, refill_rate=0.05
            ),
            rate_limit_config=RateLimitConfig(
                tenant_capacity=20,
                tenant_refill_rate=5.0,
                api_key_capacity=2,
                api_key_refill_rate=0.05,
                tenant_search_capacity=10,
                tenant_search_refill_rate=1.0,
                api_key_search_capacity=10,
                api_key_search_refill_rate=1.0,
            ),
        )
        tenant, issued = bootstrap_tenant(
            "preauth-coexist-ws",
            "k1",
            session_factory=pg_preauth_session_factory,
        )
        auth_headers = {"Authorization": f"Bearer {issued.full_key}"}
        fake_key = generate_api_key().full_key

        caplog.set_level(logging.INFO, logger="vectorforge")
        client_ip = "203.0.113.88"

        async def _exercise() -> tuple[list[int], str, list[str]]:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(
                    app=application, client=(client_ip, 52000)
                ),
                base_url="http://testserver",
            ) as client:
                s1 = (await client.get("/collections", headers=auth_headers)).status_code
                s2 = (await client.get("/collections", headers=auth_headers)).status_code
                # 3rd request passes pre-auth (cap=4) and hits tenant api_key bucket (cap=2).
                s3 = (await client.get("/collections", headers=auth_headers)).status_code
                # 4th invalid attempt consumes last pre-auth token without creating tenant usage.
                s4 = (
                    await client.get(
                        "/collections",
                        headers={"Authorization": f"Bearer {fake_key}"},
                    )
                ).status_code
                # 5th attempt hits pre-auth 429.
                s5 = (await client.get("/collections", headers=auth_headers)).status_code
                metrics_text = (await client.get("/metrics")).text

            redis_client = create_test_redis_client(get_validated_test_redis_url())
            try:
                usage = await UsageService(
                    redis_client, key_prefix=test_redis_prefix
                ).get_tenant_usage(tenant.id)
                keys = [
                    k
                    async for k in redis_client.scan_iter(
                        match=f"{test_redis_prefix}:*"
                    )
                ]
            finally:
                await redis_client.aclose()
                if application.state.redis is not None:
                    await application.state.redis.aclose()
                    application.state.redis = None

            assert usage.permitted == 2
            assert usage.rejected == 1
            return [s1, s2, s3, s4, s5], metrics_text, keys

        statuses, metrics_text, keys = asyncio.run(_exercise())

        assert statuses == [200, 200, 429, 401, 429]
        assert 'scope="pre_auth_ip"' in metrics_text

        combined_observability = f"{metrics_text}\n{caplog.text}"
        for sensitive in (
            client_ip,
            issued.full_key,
            issued.secret,
            fake_key,
            _TEST_IP_SECRET,
            str(tenant.id),
            tenant.name,
        ):
            assert sensitive not in combined_observability

        for key in keys:
            assert client_ip not in key
            assert _TEST_IP_SECRET not in key

    def test_h_concurrent_requests_enforce_atomic_capacity(
        self,
        isolated_app_factory,
        pg_preauth_session_factory: sessionmaker[Session],
    ) -> None:
        application = _wire_app(
            isolated_app_factory,
            pg_preauth_session_factory,
            pre_auth_config=PreAuthRateLimitConfig(
                capacity=5, refill_rate=0.01
            ),
        )

        async def _burst() -> list[int]:
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(
                        app=application, client=("198.51.100.200", 53000)
                    ),
                    base_url="http://testserver",
                ) as client:
                    responses = await asyncio.gather(
                        *[client.get("/collections") for _ in range(15)]
                    )
                return [r.status_code for r in responses]
            finally:
                if application.state.redis is not None:
                    await application.state.redis.aclose()
                    application.state.redis = None

        statuses = asyncio.run(_burst())

        assert statuses.count(401) == 5
        assert statuses.count(429) == 10
