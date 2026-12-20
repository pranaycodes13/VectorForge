from pathlib import Path

import pytest
import yaml

from app.core.http_security import (
    DEFAULT_LOCAL_ALLOWED_HOSTS,
    HttpSecuritySettings,
    are_docs_enabled,
    get_http_security_settings,
    parse_allowed_hosts,
    parse_cors_origins,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"


class TestAllowedHostsParsing:
    def test_defaults_outside_strict_environments(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_ALLOWED_HOSTS", raising=False)
        for env in ("local", "development", "test"):
            assert (
                parse_allowed_hosts(environment=env)
                == DEFAULT_LOCAL_ALLOWED_HOSTS
            )

    @pytest.mark.parametrize("env", ["staging", "production"])
    def test_requires_explicit_hosts_in_strict_environments(
        self,
        env: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_ALLOWED_HOSTS", raising=False)
        with pytest.raises(ValueError, match="VECTORFORGE_ALLOWED_HOSTS"):
            parse_allowed_hosts(environment=env)

        with pytest.raises(ValueError, match="VECTORFORGE_ALLOWED_HOSTS"):
            parse_allowed_hosts("   ", environment=env)

    @pytest.mark.parametrize("env", ["local", "staging", "production"])
    @pytest.mark.parametrize(
        "bad_hosts",
        [
            "*",
            "api.example.com,*",
            "*.example.com",
            "api.example.com,",
            "api.example.com,,localhost",
            "https://api.example.com",
            "api.example.com/v1",
            "api.example.com?x=1",
            "api.example.com#frag",
            "user@api.example.com",
            "api.example.com:8010",
            "bad host",
            "999.999.999.999",
            "[::zz]",
            ".leading.dot",
            "trailing.dot.",
        ],
    )
    def test_rejects_wildcards_and_malformed_hosts(
        self,
        env: str,
        bad_hosts: str,
    ) -> None:
        with pytest.raises(ValueError):
            parse_allowed_hosts(bad_hosts, environment=env)

    def test_normalizes_and_deduplicates_valid_hosts(self) -> None:
        parsed = parse_allowed_hosts(
            " API.Example.com, api, 127.0.0.1, [::1], api.example.com ",
            environment="production",
        )
        assert parsed == ("api.example.com", "api", "127.0.0.1", "[::1]")

    def test_rejects_invalid_environment(self) -> None:
        with pytest.raises(ValueError, match="VECTORFORGE_ENVIRONMENT"):
            parse_allowed_hosts("localhost", environment="qa")


class TestCorsOriginsParsing:
    def test_disabled_when_unset_or_blank(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_CORS_ORIGINS", raising=False)
        assert parse_cors_origins(environment="production") == ()
        assert parse_cors_origins("   ", environment="production") == ()

    @pytest.mark.parametrize(
        "bad_origin",
        [
            "*",
            "https://app.example.com,*",
            "https://*.example.com",
            "app.example.com",
            "ftp://app.example.com",
            "https://app.example.com/",
            "https://app.example.com/api",
            "https://app.example.com?x=1",
            "https://app.example.com#frag",
            "https://user:pass@app.example.com",
            "https://app.example.com:99999",
            "https://app.example.com,",
            "https://bad origin.com",
        ],
    )
    def test_rejects_wildcards_and_malformed_origins(
        self, bad_origin: str
    ) -> None:
        with pytest.raises(ValueError):
            parse_cors_origins(bad_origin, environment="local")

    @pytest.mark.parametrize("env", ["staging", "production"])
    def test_requires_https_in_strict_environments(self, env: str) -> None:
        with pytest.raises(ValueError, match="https://"):
            parse_cors_origins("http://app.example.com", environment=env)

    def test_allows_http_locally_and_normalizes_https(self) -> None:
        assert parse_cors_origins(
            "http://localhost:3000, https://App.Example.com:8443, http://localhost:3000",
            environment="local",
        ) == ("http://localhost:3000", "https://app.example.com:8443")


class TestDocsToggleAndBundle:
    def test_docs_defaults_by_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_DOCS_ENABLED", raising=False)
        assert are_docs_enabled(environment="local") is True
        assert are_docs_enabled(environment="development") is True
        assert are_docs_enabled(environment="test") is True
        assert are_docs_enabled(environment="staging") is False
        assert are_docs_enabled(environment="production") is False

    def test_docs_explicit_overrides_and_validation(self) -> None:
        assert are_docs_enabled("true", environment="production") is True
        assert are_docs_enabled("1", environment="production") is True
        assert are_docs_enabled("false", environment="local") is False
        assert are_docs_enabled("0", environment="local") is False

        with pytest.raises(ValueError, match="VECTORFORGE_DOCS_ENABLED"):
            are_docs_enabled("maybe", environment="production")

    def test_get_http_security_settings_from_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "production")
        monkeypatch.setenv(
            "VECTORFORGE_ALLOWED_HOSTS", "api.example.com,api,127.0.0.1"
        )
        monkeypatch.setenv("VECTORFORGE_CORS_ORIGINS", "https://app.example.com")
        monkeypatch.setenv("VECTORFORGE_DOCS_ENABLED", "false")
        monkeypatch.setenv("VECTORFORGE_TRUSTED_PROXY_CIDRS", "172.28.0.0/24")

        settings = get_http_security_settings()
        assert isinstance(settings, HttpSecuritySettings)
        assert settings.allowed_hosts == ("api.example.com", "api", "127.0.0.1")
        assert settings.cors_origins == ("https://app.example.com",)
        assert settings.docs_enabled is False
        assert len(settings.trusted_proxy_cidrs) == 1


class TestDeploymentArtifactsValidation:
    def test_dockerfile_is_pinned_non_root_and_single_worker(self) -> None:
        dockerfile = (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8")

        assert (
            "python:3.13.18-slim-trixie@sha256:493c6c74ffc9a9c235ac232846b1fef2820e08dcdf3ac3218b31a9ca074ff66d"
            in dockerfile
        )
        assert "apt-get upgrade" in dockerfile
        assert "pip==26.3.1" in dockerfile
        assert "pip uninstall -y pip" in dockerfile
        assert "ensurepip" in dockerfile
        assert ":latest" not in dockerfile
        assert "USER 10001:10001" in dockerfile
        assert "requirements.prod.txt" in dockerfile
        assert '"--workers", "1"' in dockerfile
        assert '"--no-access-log"' in dockerfile
        assert '"--proxy-headers"' in dockerfile
        assert "HEALTHCHECK" in dockerfile

    def test_production_requirements_match_pinned_versions_without_dev_tools(
        self,
    ) -> None:
        raw_root = (REPO_ROOT / "requirements.txt").read_bytes()
        root_encoding = (
            "utf-16" if raw_root.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
        )
        root_pins = {
            line.strip().lower(): line.strip()
            for line in raw_root.decode(root_encoding).splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        prod_lines = [
            line.strip()
            for line in (BACKEND_DIR / "requirements.prod.txt")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

        assert len(prod_lines) > 0
        for line in prod_lines:
            assert "==" in line
            assert line.lower() in root_pins

        prod_names = {line.split("==", 1)[0].lower() for line in prod_lines}
        for dev_pkg in (
            "pytest",
            "pytest-cov",
            "coverage",
            "ruff",
            "watchfiles",
            "httpx",
        ):
            assert dev_pkg not in prod_names

    def test_caddyfile_blocks_public_metrics_before_reverse_proxy(self) -> None:
        caddyfile = (REPO_ROOT / "docker" / "Caddyfile").read_text(
            encoding="utf-8"
        )

        assert "{$DOMAIN}" in caddyfile
        assert "{$ACME_EMAIL}" in caddyfile
        assert "Strict-Transport-Security" in caddyfile
        assert "X-Content-Type-Options" in caddyfile
        assert "Referrer-Policy" in caddyfile
        assert "X-Frame-Options" in caddyfile
        assert "-Server" in caddyfile

        metrics_idx = caddyfile.index("@blocked_metrics")
        respond_idx = caddyfile.index("respond 404")
        proxy_idx = caddyfile.index("reverse_proxy api:8010")
        assert "/metrics /metrics/*" in caddyfile
        assert metrics_idx < respond_idx < proxy_idx

    def test_production_compose_hardening_and_local_compose_preserved(
        self,
    ) -> None:
        prod_compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.production.yml").read_text(
                encoding="utf-8"
            )
        )
        services = prod_compose["services"]
        assert set(services) == {"api", "caddy"}

        api_svc = services["api"]
        assert "ports" not in api_svc
        assert api_svc["expose"] == ["8010"]
        assert api_svc["read_only"] is True
        assert api_svc["mem_limit"] == "512m"
        assert float(api_svc["cpus"]) == 1.0
        assert int(api_svc["pids_limit"]) == 128
        assert "ALL" in api_svc["cap_drop"]
        assert "no-new-privileges:true" in api_svc["security_opt"]
        assert any(
            item.startswith("/tmp:") for item in api_svc.get("tmpfs", [])
        )
        assert "healthcheck" in api_svc
        volumes = api_svc.get("volumes", [])
        assert any(":/run/secrets/database_url:ro" in item for item in volumes)
        assert any(":/run/secrets/redis_url:ro" in item for item in volumes)
        assert any(":/run/secrets/postgres_ca.crt:ro" in item for item in volumes)
        assert any(":/run/secrets/redis_ca.crt:ro" in item for item in volumes)
        assert api_svc["environment"]["DATABASE_URL_FILE"] == "/run/secrets/database_url"
        assert api_svc["environment"]["VECTORFORGE_REDIS_URL_FILE"] == "/run/secrets/redis_url"
        assert "DATABASE_URL" not in api_svc["environment"]
        assert "VECTORFORGE_REDIS_URL" not in api_svc["environment"]
        assert api_svc["environment"]["VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT"] == "false"
        assert "FORWARDED_ALLOW_IPS" in api_svc["environment"]
        assert "VECTORFORGE_TRUSTED_PROXY_CIDRS" in api_svc["environment"]
        assert "VECTORFORGE_PREAUTH_IP_HASH_SECRET" in api_svc["environment"]

        caddy_svc = services["caddy"]
        assert "@sha256:" in caddy_svc["image"]
        assert ":latest" not in caddy_svc["image"]
        assert set(caddy_svc["ports"]) == {"80:80", "443:443"}
        assert "NET_BIND_SERVICE" in caddy_svc["cap_add"]
        assert "ALL" in caddy_svc["cap_drop"]
        assert "caddy_data" in prod_compose["volumes"]
        assert "caddy_config" in prod_compose["volumes"]

        local_compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        )
        assert set(local_compose["services"]) == {
            "postgres",
            "vectorforge-redis",
        }

    def test_production_env_template_is_sanitized(self) -> None:
        template = (REPO_ROOT / ".env.production.example").read_text(
            encoding="utf-8"
        )
        assert "VECTORFORGE_ENVIRONMENT=production" in template
        assert "VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false" in template
        assert "VECTORFORGE_DOCS_ENABLED=false" in template
        assert "sslmode=verify-full" in template
        assert "rediss://" in template
        assert "DATABASE_URL_SECRET_FILE=" in template
        assert "VECTORFORGE_REDIS_URL_SECRET_FILE=" in template
        assert "POSTGRES_CA_FILE=" in template
        assert "REDIS_CA_FILE=" in template
        assert "VECTORFORGE_PREAUTH_IP_HASH_SECRET=" in template
        assert "VECTORFORGE_TRUSTED_PROXY_CIDRS=" in template
        assert "VECTORFORGE_PREAUTH_RATE_LIMIT_CAPACITY=" in template
        assert "VECTORFORGE_ALLOWED_HOSTS=*" not in template
        assert "VECTORFORGE_CORS_ORIGINS=*" not in template
