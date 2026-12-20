import pytest

import app.database.session as session_module
from app.core.database_monitor import is_engine_instrumented
from app.database.session import (
    DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS,
    DEFAULT_DB_MAX_OVERFLOW,
    DEFAULT_DB_POOL_SIZE,
    DEFAULT_DB_POOL_TIMEOUT_SECONDS,
    DEFAULT_DB_STATEMENT_TIMEOUT_MS,
    DatabaseConfig,
    create_db_engine,
)
from tests.isolation import get_validated_test_database_url


def test_database_config_defaults_and_env_parsing(monkeypatch):
    for var in (
        "VECTORFORGE_DB_POOL_SIZE",
        "VECTORFORGE_DB_MAX_OVERFLOW",
        "VECTORFORGE_DB_POOL_TIMEOUT_SECONDS",
        "VECTORFORGE_DB_STATEMENT_TIMEOUT_MS",
        "VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS",
    ):
        monkeypatch.delenv(var, raising=False)

    defaults = DatabaseConfig.from_env()
    assert defaults.pool_size == DEFAULT_DB_POOL_SIZE == 5
    assert defaults.max_overflow == DEFAULT_DB_MAX_OVERFLOW == 10
    assert defaults.pool_timeout == DEFAULT_DB_POOL_TIMEOUT_SECONDS == 30.0
    assert defaults.statement_timeout_ms == DEFAULT_DB_STATEMENT_TIMEOUT_MS == 30000
    assert (
        defaults.idle_in_transaction_timeout_ms
        == DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS
        == 60000
    )
    assert defaults.max_connections == 15

    monkeypatch.setenv("VECTORFORGE_DB_POOL_SIZE", "8")
    monkeypatch.setenv("VECTORFORGE_DB_MAX_OVERFLOW", "0")
    monkeypatch.setenv("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "12.5")
    monkeypatch.setenv("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "45000")
    monkeypatch.setenv("VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "90000")

    configured = DatabaseConfig.from_env()
    assert configured.pool_size == 8
    assert configured.max_overflow == 0
    assert configured.pool_timeout == 12.5
    assert configured.statement_timeout_ms == 45000
    assert configured.idle_in_transaction_timeout_ms == 90000
    assert configured.max_connections == 8


@pytest.mark.parametrize(
    ("env_var", "bad_value"),
    [
        ("VECTORFORGE_DB_POOL_SIZE", "0"),
        ("VECTORFORGE_DB_POOL_SIZE", "-2"),
        ("VECTORFORGE_DB_POOL_SIZE", "2.5"),
        ("VECTORFORGE_DB_POOL_SIZE", "abc"),
        ("VECTORFORGE_DB_POOL_SIZE", ""),
        ("VECTORFORGE_DB_MAX_OVERFLOW", "-1"),
        ("VECTORFORGE_DB_MAX_OVERFLOW", "1.5"),
        ("VECTORFORGE_DB_MAX_OVERFLOW", "none"),
        ("VECTORFORGE_DB_MAX_OVERFLOW", ""),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "0"),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "-5"),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "nan"),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "inf"),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "-inf"),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "bad"),
        ("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", ""),
        ("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "0"),
        ("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "-100"),
        ("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "10.5"),
        ("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "disabled"),
        ("VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "0"),
        ("VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "-1"),
        ("VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "5.5"),
        ("VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "off"),
    ],
)
def test_database_config_rejects_invalid_env_values_without_secret_leak(
    monkeypatch,
    env_var: str,
    bad_value: str,
):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://vf:TOP_SECRET_DB_PW@127.0.0.1:5435/vectorforge",
    )
    monkeypatch.setenv(env_var, bad_value)
    with pytest.raises(ValueError) as exc_info:
        DatabaseConfig.from_env()
    assert "TOP_SECRET_DB_PW" not in str(exc_info.value)


def test_database_config_rejects_booleans_and_non_finite_direct_values():
    with pytest.raises(TypeError):
        DatabaseConfig(pool_size=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DatabaseConfig(max_overflow=False)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DatabaseConfig(pool_timeout=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DatabaseConfig(pool_timeout=float("nan"))
    with pytest.raises(ValueError):
        DatabaseConfig(pool_timeout=float("inf"))
    with pytest.raises(TypeError):
        DatabaseConfig(statement_timeout_ms=False)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DatabaseConfig(idle_in_transaction_timeout_ms=True)  # type: ignore[arg-type]


def test_create_db_engine_applies_env_options_and_single_default_instrumentation(
    monkeypatch,
):
    captured: list[dict[str, object]] = []

    def fake_create_engine(url: str, **kwargs: object):
        captured.append({"url": url, **kwargs})
        return {"fake_engine": True, "kwargs": kwargs}

    monkeypatch.setattr(session_module, "create_engine", fake_create_engine)
    monkeypatch.setenv("VECTORFORGE_DB_POOL_SIZE", "7")
    monkeypatch.setenv("VECTORFORGE_DB_MAX_OVERFLOW", "3")
    monkeypatch.setenv("VECTORFORGE_DB_POOL_TIMEOUT_SECONDS", "15")
    monkeypatch.setenv("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "25000")
    monkeypatch.setenv("VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "50000")

    engine = create_db_engine(
        "postgresql+psycopg://user:pw@127.0.0.1:5435/vectorforge_test"
    )
    assert isinstance(engine, dict)
    assert len(captured) == 1
    call = captured[0]
    assert call["pool_size"] == 7
    assert call["max_overflow"] == 3
    assert call["pool_timeout"] == 15.0
    assert call["pool_pre_ping"] is True
    assert call["connect_args"] == {
        "options": (
            "-c statement_timeout=25000 "
            "-c idle_in_transaction_session_timeout=50000"
        )
    }

    # Explicit engine on real test URL remains lazy & instruments once
    monkeypatch.undo()
    real_engine = create_db_engine(
        get_validated_test_database_url("TEST_DATABASE_URL"),
        pool_size=2,
        max_overflow=1,
    )
    try:
        assert not is_engine_instrumented(real_engine)
    finally:
        real_engine.dispose()
