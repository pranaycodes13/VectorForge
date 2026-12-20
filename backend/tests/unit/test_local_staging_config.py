from pathlib import Path

import pytest
import yaml

from app.core.metrics import create_metrics
from app.main import create_app
from app.services.pre_auth_rate_limit_service import PreAuthRateLimitService
from app.services.rate_limit_service import (
    DEFAULT_KEY_PREFIX,
    RateLimitService,
    resolve_redis_key_prefix,
)
from app.services.usage_service import UsageService

REPO_ROOT = Path(__file__).resolve().parents[3]


class _FakeRedis:
    def register_script(self, _script: str):
        async def _noop(**_kwargs):
            return ["1", "", "0", "1", "1", "60"]

        return _noop


class TestRedisKeyPrefixResolution:
    def test_defaults_to_vf_and_respects_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_REDIS_KEY_PREFIX", raising=False)
        assert resolve_redis_key_prefix() == DEFAULT_KEY_PREFIX

        monkeypatch.setenv("VECTORFORGE_REDIS_KEY_PREFIX", "vfstage")
        assert resolve_redis_key_prefix() == "vfstage"

        fake = _FakeRedis()
        rl = RateLimitService(fake)  # type: ignore[arg-type]
        preauth = PreAuthRateLimitService(fake)  # type: ignore[arg-type]
        usage = UsageService(fake)  # type: ignore[arg-type]
        assert rl.key_prefix == "vfstage"
        assert preauth.key_prefix == "vfstage"
        assert usage.key_prefix == "vfstage"
        assert preauth.build_redis_key("127.0.0.1").startswith("vfstage:preauth:ip:")

        app = create_app(metrics=create_metrics())
        assert app.state.rate_limit_key_prefix == "vfstage"

    @pytest.mark.parametrize("bad_prefix", ["", "   ", "vf:bad", "bad prefix", "a" * 33])
    def test_rejects_invalid_prefix(
        self, bad_prefix: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(ValueError, match="key_prefix"):
            resolve_redis_key_prefix(bad_prefix)

        if bad_prefix != "":
            monkeypatch.setenv("VECTORFORGE_REDIS_KEY_PREFIX", bad_prefix)
            with pytest.raises(ValueError, match="key_prefix"):
                resolve_redis_key_prefix()


class TestLocalStagingArtifacts:
    def test_local_staging_compose_isolation_and_hardening(self) -> None:
        compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.local-staging.yml").read_text(
                encoding="utf-8"
            )
        )
        services = compose["services"]
        assert set(services) == {"api"}

        api = services["api"]
        assert api["image"] == "vectorforge-api:${VECTORFORGE_IMAGE_TAG:-local-staging}"
        assert api["ports"] == ["127.0.0.1:8011:8010"]
        assert api["read_only"] is True
        assert "ALL" in api["cap_drop"]
        assert "no-new-privileges:true" in api["security_opt"]
        assert "extra_hosts" not in api
        assert compose["networks"] == {"vectorforge_default": {"external": True}}
        assert "vectorforge_default" in api["networks"]
        assert "--workers" in api["command"]
        assert api["command"][api["command"].index("--workers") + 1] == "1"
        assert "--no-proxy-headers" in api["command"]
        assert "--proxy-headers" not in api["command"]
        assert api["environment"]["VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT"] == "false"
        assert (
            api["environment"]["VECTORFORGE_REDIS_KEY_PREFIX"]
            == "${VECTORFORGE_REDIS_KEY_PREFIX:-vfstage}"
        )

    def test_local_staging_env_template_uses_placeholders_and_isolated_targets(
        self,
    ) -> None:
        text = (REPO_ROOT / ".env.local-staging.example").read_text(
            encoding="utf-8"
        )
        assert "VECTORFORGE_ENVIRONMENT=local" in text
        assert "VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false" in text
        assert "vectorforge_staging_app:CHANGE_ME_STAGING_APP_PASSWORD@vectorforge-postgres:5432/vectorforge_staging" in text
        assert "redis://vectorforge-redis:6379/2" in text
        assert "VECTORFORGE_REDIS_KEY_PREFIX=vfstage" in text
        assert "VECTORFORGE_ALLOWED_HOSTS=127.0.0.1,localhost" in text
        assert "VECTORFORGE_DOCS_ENABLED=false" in text
        assert "VECTORFORGE_DB_POOL_SIZE=3" in text
        assert "VECTORFORGE_DB_MAX_OVERFLOW=2" in text
        assert "VECTORFORGE_DB_POOL_TIMEOUT_SECONDS=5.0" in text
        assert "CHANGE_ME_STAGING_APP_PASSWORD" in text
        assert "CHANGE_ME_LOCAL_STAGING_HMAC_SECRET" in text

    def test_dev_and_prod_compose_files_remain_separate(self) -> None:
        dev_compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        )
        prod_compose = yaml.safe_load(
            (REPO_ROOT / "docker-compose.production.yml").read_text(
                encoding="utf-8"
            )
        )
        assert set(dev_compose["services"]) == {"postgres", "vectorforge-redis"}
        assert set(prod_compose["services"]) == {"api", "caddy"}
