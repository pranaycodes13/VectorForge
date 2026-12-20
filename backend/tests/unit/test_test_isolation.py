import pytest

from tests.isolation import (
    assert_safe_runtime_redis_target,
    create_isolated_test_app,
    generate_test_redis_prefix,
    get_validated_test_database_url,
    get_validated_test_redis_url,
    validate_test_database_url,
    validate_test_redis_prefix,
    validate_test_redis_url,
)


def test_missing_test_redis_url_fails_without_dev_fallback(
    monkeypatch,
    tmp_path,
):
    import tests.isolation as isolation_mod

    monkeypatch.setattr(isolation_mod, "_PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("TEST_REDIS_URL", raising=False)
    monkeypatch.setenv("VECTORFORGE_REDIS_URL", "redis://127.0.0.1:6380/0")

    with pytest.raises(RuntimeError, match="TEST_REDIS_URL"):
        get_validated_test_redis_url()


def test_missing_test_database_url_fails_without_dev_fallback(
    monkeypatch,
    tmp_path,
):
    import tests.isolation as isolation_mod

    monkeypatch.setattr(isolation_mod, "_PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge",
    )

    with pytest.raises(RuntimeError, match="TEST_DATABASE_URL"):
        get_validated_test_database_url()


@pytest.mark.parametrize(
    "bad_redis_url",
    [
        "",
        "   ",
        "http://127.0.0.1:6380/1",
        "redis://127.0.0.1:6380",
        "redis://127.0.0.1:6380/",
        "redis://127.0.0.1:6380/0",
        "redis://localhost:6380/0",
        "redis://default:SUPERSECRET@127.0.0.1:6380/0",
        "redis://127.0.0.1:6379/1",
        "redis://localhost:6379/2",
        "redis://agentflow-redis:6380/1",
        "redis://vectorforge-redis:6380/0",
    ],
)
def test_validate_test_redis_url_rejects_unsafe_targets_without_secret_leak(
    bad_redis_url: str,
):
    with pytest.raises(ValueError) as exc_info:
        validate_test_redis_url(
            bad_redis_url,
            dev_redis_url="redis://127.0.0.1:6380/0",
        )
    assert "SUPERSECRET" not in str(exc_info.value)


def test_validate_test_redis_url_rejects_match_with_dev_url_and_accepts_db1():
    with pytest.raises(ValueError, match="must not match"):
        validate_test_redis_url(
            "redis://localhost:6390/2",
            dev_redis_url="redis://127.0.0.1:6390/2",
        )

    valid = "redis://127.0.0.1:6380/1"
    assert (
        validate_test_redis_url(
            valid,
            dev_redis_url="redis://127.0.0.1:6380/0",
        )
        == valid
    )


@pytest.mark.parametrize(
    "bad_db_url",
    [
        "",
        "sqlite:///test.db",
        "postgresql+psycopg://user:SECRET_PG@127.0.0.1:5435/vectorforge",
        "postgresql+psycopg://user:pw@127.0.0.1:5434/agentflow_test",
        "postgresql+psycopg://user:pw@127.0.0.1:5433/asciidoc_test",
        "postgresql+psycopg://user:pw@127.0.0.1:5435/app_db",
    ],
)
def test_validate_test_database_url_rejects_dev_and_shared_dbs(
    bad_db_url: str,
):
    with pytest.raises(ValueError) as exc_info:
        validate_test_database_url(
            bad_db_url,
            dev_database_url=(
                "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge"
            ),
        )
    assert "SECRET_PG" not in str(exc_info.value)


def test_validate_test_database_url_rejects_equal_to_dev_and_accepts_test_dbs():
    dev_url = "postgresql+psycopg://user:pw@127.0.0.1:5435/custom_test"
    with pytest.raises(ValueError, match="must not match"):
        validate_test_database_url(
            "postgresql+psycopg://user:pw@localhost:5435/custom_test",
            dev_database_url=dev_url,
        )

    assert (
        validate_test_database_url(
            "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge_test",
            dev_database_url=(
                "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge"
            ),
        )
        == "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge_test"
    )
    assert (
        validate_test_database_url(
            "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge_mig_test_abc",
            dev_database_url=(
                "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge"
            ),
        )
        == "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge_mig_test_abc"
    )


def test_prefix_generation_validation_and_isolated_app_factory(monkeypatch):
    monkeypatch.setenv("TEST_REDIS_URL", "redis://127.0.0.1:6380/1")
    p1 = generate_test_redis_prefix()
    p2 = generate_test_redis_prefix()
    assert p1 != p2
    assert p1.startswith("vftest_")

    for bad_prefix in ("vf", "", "vftest_*", "vftest_bad?", "prod_prefix"):
        with pytest.raises(ValueError):
            validate_test_redis_prefix(bad_prefix)

    app = create_isolated_test_app()
    assert app.state.redis_url == "redis://127.0.0.1:6380/1"
    assert app.state.rate_limit_key_prefix.startswith("vftest_")
    assert app.state.rate_limit_key_prefix != "vf"

    with pytest.raises(RuntimeError, match="DB 0"):
        assert_safe_runtime_redis_target("redis://127.0.0.1:6380/0")
    with pytest.raises(RuntimeError, match="AgentFlow"):
        assert_safe_runtime_redis_target("redis://127.0.0.1:6379/1")
