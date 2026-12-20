import logging
import os

import pytest

import app.core.redis as redis_module
import app.database.session as session_module
from app.core.exceptions import RateLimiterUnavailableError, StorageError
from app.core.redis import get_redis_url
from app.core.secrets import DEFAULT_MAX_SECRET_FILE_BYTES, resolve_env_or_file_secret
from app.database.session import get_database_url


def _clear_secret_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_module, "_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(redis_module, "_PROJECT_ROOT", tmp_path)
    for var in (
        "DATABASE_URL",
        "DATABASE_URL_FILE",
        "VECTORFORGE_REDIS_URL",
        "VECTORFORGE_REDIS_URL_FILE",
        "VECTORFORGE_ENVIRONMENT",
        "VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT",
    ):
        monkeypatch.delenv(var, raising=False)


def test_direct_urls_still_work_when_file_var_absent(monkeypatch, tmp_path):
    _clear_secret_env(monkeypatch, tmp_path)
    pg_url = "postgresql+psycopg://user:secret@db.internal:5432/vectorforge?sslmode=verify-full"
    redis_url = "rediss://user:secret@redis.internal:6380/0?ssl_cert_reqs=required"
    monkeypatch.setenv("DATABASE_URL", pg_url)
    monkeypatch.setenv("VECTORFORGE_REDIS_URL", redis_url)

    assert get_database_url() == pg_url
    assert get_redis_url() == redis_url


def test_secret_files_resolved_and_trailing_newlines_stripped(monkeypatch, tmp_path):
    _clear_secret_env(monkeypatch, tmp_path)
    pg_file = tmp_path / "database_url"
    redis_file = tmp_path / "redis_url"
    pg_secret = "postgresql+psycopg://vf_user:supersecret@pg.internal:5432/vf?sslmode=verify-full"
    redis_secret = "rediss://:superredissecret@redis.internal:6380/0?ssl_cert_reqs=required"
    pg_file.write_bytes((pg_secret + "\r\n").encode("utf-8"))
    redis_file.write_bytes((redis_secret + "\n\n").encode("utf-8"))

    monkeypatch.setenv("DATABASE_URL_FILE", str(pg_file))
    monkeypatch.setenv("VECTORFORGE_REDIS_URL_FILE", str(redis_file))

    assert get_database_url() == pg_secret
    assert get_redis_url() == redis_secret
    assert os.getenv("DATABASE_URL") is None
    assert os.getenv("VECTORFORGE_REDIS_URL") is None


def test_both_direct_url_and_file_rejected(monkeypatch, tmp_path):
    _clear_secret_env(monkeypatch, tmp_path)
    secret_marker = "TOPSECRET_VALUE_MUST_NOT_LEAK"
    pg_file = tmp_path / "db_secret"
    pg_file.write_text(
        f"postgresql+psycopg://u:{secret_marker}@db:5432/vf",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATABASE_URL", f"postgresql+psycopg://u:{secret_marker}@db:5432/vf")
    monkeypatch.setenv("DATABASE_URL_FILE", str(pg_file))

    with pytest.raises(StorageError) as exc_info:
        get_database_url()
    assert secret_marker not in str(exc_info.value)

    redis_file = tmp_path / "redis_secret"
    redis_file.write_text(f"rediss://:{secret_marker}@r:6380/0", encoding="utf-8")
    monkeypatch.setenv("VECTORFORGE_REDIS_URL", f"rediss://:{secret_marker}@r:6380/0")
    monkeypatch.setenv("VECTORFORGE_REDIS_URL_FILE", str(redis_file))

    with pytest.raises(RateLimiterUnavailableError) as r_exc:
        get_redis_url()
    assert secret_marker not in str(r_exc.value)


def test_missing_empty_whitespace_nul_and_oversized_secret_files_rejected(
    monkeypatch,
    tmp_path,
):
    _clear_secret_env(monkeypatch, tmp_path)

    # Missing file
    monkeypatch.setenv("DATABASE_URL_FILE", str(tmp_path / "does_not_exist"))
    with pytest.raises(StorageError):
        get_database_url()

    # Empty file
    empty_file = tmp_path / "empty"
    empty_file.write_text("\n\r\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL_FILE", str(empty_file))
    with pytest.raises(StorageError):
        get_database_url()

    # Whitespace-only file
    ws_file = tmp_path / "ws"
    ws_file.write_text("   \n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL_FILE", str(ws_file))
    with pytest.raises(StorageError):
        get_database_url()

    # NUL byte in file
    nul_file = tmp_path / "nul"
    nul_file.write_bytes(b"rediss://:secret\x00value@redis:6380/0")
    monkeypatch.setenv("VECTORFORGE_REDIS_URL_FILE", str(nul_file))
    with pytest.raises(RateLimiterUnavailableError) as exc_nul:
        get_redis_url()
    assert "secret" not in str(exc_nul.value)

    # Oversized file
    big_file = tmp_path / "big"
    big_file.write_text("a" * (DEFAULT_MAX_SECRET_FILE_BYTES + 10), encoding="utf-8")
    monkeypatch.setenv("VECTORFORGE_REDIS_URL_FILE", str(big_file))
    with pytest.raises(RateLimiterUnavailableError):
        get_redis_url()


def test_permission_denied_secret_file_rejected_without_leaking(
    monkeypatch,
    tmp_path,
    caplog,
):
    _clear_secret_env(monkeypatch, tmp_path)
    locked = tmp_path / "locked_secret"
    locked.write_text("postgresql+psycopg://u:HIDDEN_PASS@db:5432/vf", encoding="utf-8")

    def _raise_perm(*args, **kwargs):
        raise PermissionError("Permission denied")

    monkeypatch.setattr("pathlib.Path.open", _raise_perm)
    monkeypatch.setenv("DATABASE_URL_FILE", str(locked))

    with caplog.at_level(logging.DEBUG), pytest.raises(StorageError) as exc_info:
        get_database_url()

    assert "HIDDEN_PASS" not in str(exc_info.value)
    assert "HIDDEN_PASS" not in caplog.text


def test_invalid_utf8_secret_file_rejected_safely(monkeypatch, tmp_path):
    _clear_secret_env(monkeypatch, tmp_path)
    bad = tmp_path / "bad_utf8"
    bad.write_bytes(b"\xff\xfe\xfd")
    monkeypatch.setenv("TEST_SECRET_FILE", str(bad))

    with pytest.raises(ValueError, match="UTF-8"):
        resolve_env_or_file_secret(
            "TEST_SECRET",
            "TEST_SECRET_FILE",
            error_cls=ValueError,
        )
