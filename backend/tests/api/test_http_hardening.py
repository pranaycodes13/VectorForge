import pytest
from fastapi.testclient import TestClient

from app.core.metrics import create_metrics
from app.main import create_app
from tests.isolation import get_validated_test_redis_url

_TEST_PREAUTH_SECRET = "test-only-preauth-hmac-secret-at-least-32-bytes"
_TEST_PROXY_CIDRS = "172.28.0.0/24"


def _set_strict_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    env: str = "production",
    allowed_hosts: str = "api.example.com",
) -> None:
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", env)
    monkeypatch.setenv("VECTORFORGE_ALLOWED_HOSTS", allowed_hosts)
    monkeypatch.setenv("VECTORFORGE_TRUSTED_PROXY_CIDRS", _TEST_PROXY_CIDRS)
    monkeypatch.setenv("VECTORFORGE_PREAUTH_IP_HASH_SECRET", _TEST_PREAUTH_SECRET)


def _make_app(
    *,
    key_prefix: str,
    allowed_hosts: tuple[str, ...] | None = None,
    cors_origins: tuple[str, ...] | None = None,
    docs_enabled: bool | None = None,
):
    return create_app(
        metrics=create_metrics(),
        redis_url=get_validated_test_redis_url(),
        rate_limit_key_prefix=key_prefix,
        allowed_hosts=allowed_hosts,
        cors_origins=cors_origins,
        docs_enabled=docs_enabled,
    )


class TestTrustedHostMiddleware:
    def test_local_defaults_allow_testserver_localhost_and_loopback(
        self,
        test_redis_prefix: str,
    ) -> None:
        application = _make_app(key_prefix=test_redis_prefix)
        client = TestClient(application)

        for host in ("testserver", "localhost", "localhost:8010", "127.0.0.1:8010"):
            response = client.get("/health", headers={"Host": host})
            assert response.status_code == 200

        rejected = client.get("/health", headers={"Host": "evil.example.com"})
        assert rejected.status_code == 400
        assert rejected.text == "Invalid host header"

    def test_strict_host_allows_domain_and_internal_service_without_www_redirect(
        self,
        monkeypatch: pytest.MonkeyPatch,
        test_redis_prefix: str,
    ) -> None:
        _set_strict_env(
            monkeypatch,
            env="production",
            allowed_hosts="www.example.com,api,127.0.0.1",
        )
        monkeypatch.delenv("VECTORFORGE_CORS_ORIGINS", raising=False)
        monkeypatch.delenv("VECTORFORGE_DOCS_ENABLED", raising=False)

        application = _make_app(key_prefix=test_redis_prefix)
        client = TestClient(application)

        assert (
            client.get(
                "/health", headers={"Host": "www.example.com"}
            ).status_code
            == 200
        )
        assert (
            client.get("/health", headers={"Host": "api:8010"}).status_code
            == 200
        )
        assert (
            client.get("/health", headers={"Host": "127.0.0.1:8010"}).status_code
            == 200
        )

        # Must return 400 rather than 307 redirect when www_redirect=False.
        apex_resp = client.get(
            "/health",
            headers={"Host": "example.com"},
            follow_redirects=False,
        )
        assert apex_resp.status_code == 400

    def test_production_fails_fast_without_explicit_allowed_hosts(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "production")
        monkeypatch.delenv("VECTORFORGE_ALLOWED_HOSTS", raising=False)

        with pytest.raises(ValueError, match="VECTORFORGE_ALLOWED_HOSTS"):
            create_app(metrics=create_metrics())

    def test_production_rejects_wildcard_allowed_hosts(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "production")
        monkeypatch.setenv("VECTORFORGE_ALLOWED_HOSTS", "*")

        with pytest.raises(ValueError, match="Wildcard"):
            create_app(metrics=create_metrics())

    def test_production_requires_trusted_proxy_cidrs_and_ip_hash_secret(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "production")
        monkeypatch.setenv("VECTORFORGE_ALLOWED_HOSTS", "api.example.com")
        monkeypatch.delenv("VECTORFORGE_TRUSTED_PROXY_CIDRS", raising=False)
        monkeypatch.setenv("VECTORFORGE_PREAUTH_IP_HASH_SECRET", _TEST_PREAUTH_SECRET)
        with pytest.raises(ValueError, match="VECTORFORGE_TRUSTED_PROXY_CIDRS"):
            create_app(metrics=create_metrics())

        monkeypatch.setenv("VECTORFORGE_TRUSTED_PROXY_CIDRS", _TEST_PROXY_CIDRS)
        monkeypatch.delenv("VECTORFORGE_PREAUTH_IP_HASH_SECRET", raising=False)
        with pytest.raises(ValueError, match="VECTORFORGE_PREAUTH_IP_HASH_SECRET"):
            create_app(metrics=create_metrics())

    def test_explicit_empty_allowed_hosts_raises(
        self, test_redis_prefix: str
    ) -> None:
        with pytest.raises(ValueError, match="allowed_hosts"):
            _make_app(key_prefix=test_redis_prefix, allowed_hosts=())


class TestDocsExposure:
    @pytest.mark.parametrize("env", ["staging", "production"])
    def test_docs_disabled_by_default_in_strict_environments(
        self,
        env: str,
        monkeypatch: pytest.MonkeyPatch,
        test_redis_prefix: str,
    ) -> None:
        _set_strict_env(monkeypatch, env=env, allowed_hosts="api.example.com")
        monkeypatch.delenv("VECTORFORGE_DOCS_ENABLED", raising=False)
        monkeypatch.delenv("VECTORFORGE_CORS_ORIGINS", raising=False)

        application = _make_app(key_prefix=test_redis_prefix)
        headers = {"Host": "api.example.com"}
        with TestClient(application) as client:
            assert client.get("/health", headers=headers).status_code == 200
            assert client.get("/metrics", headers=headers).status_code == 200
            assert client.get("/docs", headers=headers).status_code == 404
            assert client.get("/redoc", headers=headers).status_code == 404
            assert client.get("/openapi.json", headers=headers).status_code == 404

    def test_docs_can_be_explicitly_enabled_in_staging(
        self,
        monkeypatch: pytest.MonkeyPatch,
        test_redis_prefix: str,
    ) -> None:
        _set_strict_env(
            monkeypatch, env="staging", allowed_hosts="staging.example.com"
        )
        monkeypatch.setenv("VECTORFORGE_DOCS_ENABLED", "true")
        monkeypatch.delenv("VECTORFORGE_CORS_ORIGINS", raising=False)

        application = _make_app(key_prefix=test_redis_prefix)
        headers = {"Host": "staging.example.com"}
        with TestClient(application) as client:
            assert client.get("/docs", headers=headers).status_code == 200
            assert client.get("/openapi.json", headers=headers).status_code == 200

    def test_docs_enabled_by_default_locally(
        self,
        monkeypatch: pytest.MonkeyPatch,
        test_redis_prefix: str,
    ) -> None:
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
        monkeypatch.delenv("VECTORFORGE_DOCS_ENABLED", raising=False)

        application = _make_app(key_prefix=test_redis_prefix)
        with TestClient(application) as client:
            assert client.get("/docs").status_code == 200
            assert client.get("/redoc").status_code == 200
            assert client.get("/openapi.json").status_code == 200


class TestCorsPolicy:
    def test_cors_disabled_by_default(self, test_redis_prefix: str) -> None:
        application = _make_app(key_prefix=test_redis_prefix)
        client = TestClient(application)

        response = client.get(
            "/health", headers={"Origin": "https://app.example.com"}
        )
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers

    def test_cors_allows_configured_origin_and_preflight(
        self,
        monkeypatch: pytest.MonkeyPatch,
        test_redis_prefix: str,
    ) -> None:
        _set_strict_env(
            monkeypatch, env="production", allowed_hosts="api.example.com"
        )
        monkeypatch.setenv("VECTORFORGE_CORS_ORIGINS", "https://app.example.com")
        monkeypatch.delenv("VECTORFORGE_DOCS_ENABLED", raising=False)

        application = _make_app(key_prefix=test_redis_prefix)
        client = TestClient(application)

        allowed_resp = client.get(
            "/health",
            headers={
                "Host": "api.example.com",
                "Origin": "https://app.example.com",
            },
        )
        assert allowed_resp.status_code == 200
        assert (
            allowed_resp.headers.get("access-control-allow-origin")
            == "https://app.example.com"
        )
        assert "access-control-allow-credentials" not in allowed_resp.headers

        preflight = client.options(
            "/collections",
            headers={
                "Host": "api.example.com",
                "Origin": "https://app.example.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization,Content-Type",
            },
        )
        assert preflight.status_code == 200
        assert (
            preflight.headers.get("access-control-allow-origin")
            == "https://app.example.com"
        )

        disallowed_resp = client.get(
            "/health",
            headers={
                "Host": "api.example.com",
                "Origin": "https://evil.example.com",
            },
        )
        assert disallowed_resp.status_code == 200
        assert "access-control-allow-origin" not in disallowed_resp.headers

    def test_production_rejects_wildcard_and_insecure_cors_origins(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _set_strict_env(
            monkeypatch, env="production", allowed_hosts="api.example.com"
        )

        monkeypatch.setenv("VECTORFORGE_CORS_ORIGINS", "*")
        with pytest.raises(ValueError, match="Wildcard"):
            create_app(metrics=create_metrics())

        monkeypatch.setenv("VECTORFORGE_CORS_ORIGINS", "http://app.example.com")
        with pytest.raises(ValueError, match="https://"):
            create_app(metrics=create_metrics())
