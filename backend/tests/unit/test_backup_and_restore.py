import json
import subprocess
from pathlib import Path

import pytest

import scripts.backup_postgres as backup_mod
import scripts.verify_postgres_backup as verify_mod
from scripts.backup_postgres import (
    BackupManifest,
    build_pg_subprocess_env,
    create_postgres_backup,
    get_backup_database_url,
    parse_postgres_url,
    sanitize_database_target,
)
from scripts.verify_postgres_backup import (
    run_verified_backup_check,
    validate_restore_target_url,
    verify_backup_integrity,
)


def test_backup_url_missing_or_invalid_never_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VECTORFORGE_BACKUP_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://u:pw@localhost:5435/vectorforge"
    )
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://u:pw@localhost:5435/vectorforge_test",
    )

    with pytest.raises(ValueError, match="VECTORFORGE_BACKUP_DATABASE_URL"):
        get_backup_database_url()

    for bad_url in (
        "mysql://user:pw@localhost/db",
        "  postgresql+psycopg://u:pw@localhost:5435/db  ",
        "postgresql+psycopg://:pw@localhost:5435/db",
        "postgresql+psycopg://u:pw@localhost:5435/",
    ):
        with pytest.raises(ValueError):
            parse_postgres_url(
                bad_url, env_var_name="VECTORFORGE_BACKUP_DATABASE_URL"
            )


def test_credential_sanitization_and_subprocess_env() -> None:
    secret_pw = "SuperSecretBackupPassword!987"
    parsed = parse_postgres_url(
        f"postgresql+psycopg://vf_backup:{secret_pw}@db.example.internal:5432/vectorforge?sslmode=require",
        env_var_name="VECTORFORGE_BACKUP_DATABASE_URL",
    )
    sanitized = sanitize_database_target(parsed)
    assert sanitized == "db.example.internal:5432/vectorforge"
    assert secret_pw not in sanitized
    assert "vf_backup" not in sanitized

    child_env = build_pg_subprocess_env(parsed)
    assert child_env["PGPASSWORD"] == secret_pw
    assert child_env["PGSSLMODE"] == "require"


def test_create_backup_subprocess_args_atomic_manifest_and_preserves_prior(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_pw = "VerySecretDumpPassword_XYZ"
    monkeypatch.setenv(
        "VECTORFORGE_BACKUP_DATABASE_URL",
        f"postgresql+psycopg://backup_user:{secret_pw}@db.internal:5432/vectorforge",
    )

    existing_prior = tmp_path / "prior_backup.dump"
    existing_prior.write_bytes(b"older-archive")

    recorded_calls: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run(
        cmd: list[str],
        *,
        capture_output: bool = False,
        text: bool = False,
        check: bool = False,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        recorded_calls.append((cmd, env))
        if "--version" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="pg_dump (PostgreSQL) 17.2\n", stderr=""
            )
        file_arg = next(a for a in cmd if a.startswith("--file="))
        out_path = Path(file_arg.split("=", 1)[1])
        assert out_path.name.startswith(".")
        assert out_path.name.endswith(".dump.tmp")
        out_path.write_bytes(b"PGDMP_FAKE_CUSTOM_ARCHIVE_CONTENT")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        backup_mod, "_read_alembic_revision", lambda _url: "04e499ce2ac0"
    )
    fake_bin = tmp_path / "pg_dump"
    fake_bin.write_text("", encoding="utf-8")

    archive_path, manifest_path, manifest = create_postgres_backup(
        output_dir=tmp_path,
        pg_dump_bin=fake_bin,
    )

    assert isinstance(manifest, BackupManifest)
    assert archive_path.is_file()
    assert manifest_path.is_file()
    assert existing_prior.is_file()
    assert not list(tmp_path.glob(".*.tmp"))

    assert len(recorded_calls) == 2
    dump_cmd, dump_env = recorded_calls[1]
    assert "--format=custom" in dump_cmd
    assert "--no-password" in dump_cmd
    assert "--host=db.internal" in dump_cmd
    assert "--port=5432" in dump_cmd
    assert "--username=backup_user" in dump_cmd
    assert "--dbname=vectorforge" in dump_cmd
    assert all(secret_pw not in arg for arg in dump_cmd)
    assert dump_env is not None and dump_env["PGPASSWORD"] == secret_pw

    manifest_text = manifest_path.read_text(encoding="utf-8")
    assert secret_pw not in manifest_text
    parsed_manifest = json.loads(manifest_text)
    assert parsed_manifest["status"] == "completed"
    assert parsed_manifest["database"] == "db.internal:5432/vectorforge"
    assert parsed_manifest["alembic_revision"] == "04e499ce2ac0"
    assert parsed_manifest["archive_format"] == "custom"
    assert len(parsed_manifest["sha256"]) == 64


def test_partial_archive_cleaned_on_pg_dump_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "VECTORFORGE_BACKUP_DATABASE_URL",
        "postgresql+psycopg://backup_user:pw@db.internal:5432/vectorforge",
    )
    fake_bin = tmp_path / "pg_dump"
    fake_bin.write_text("", encoding="utf-8")

    def fake_fail_run(cmd: list[str], **_kwargs):
        if "--version" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="pg_dump (PostgreSQL) 17.2\n", stderr=""
            )
        file_arg = next(a for a in cmd if a.startswith("--file="))
        Path(file_arg.split("=", 1)[1]).write_bytes(b"partial-bytes")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="disk full")

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_fail_run)

    with pytest.raises(RuntimeError, match="pg_dump exited with code 1"):
        create_postgres_backup(output_dir=tmp_path, pg_dump_bin=fake_bin)

    assert not list(tmp_path.glob("*.dump"))
    assert not list(tmp_path.glob("*.manifest.json"))
    assert not list(tmp_path.glob(".*.tmp"))


def test_missing_pg_dump_or_pg_restore_fails_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "VECTORFORGE_BACKUP_DATABASE_URL",
        "postgresql+psycopg://backup_user:pw@db.internal:5432/vectorforge",
    )
    monkeypatch.setattr(backup_mod.shutil, "which", lambda _name: None)

    with pytest.raises(FileNotFoundError, match="pg_dump"):
        create_postgres_backup(output_dir=tmp_path)

    archive = tmp_path / "b1.dump"
    archive.write_bytes(b"abc")
    import hashlib

    sha = hashlib.sha256(b"abc").hexdigest()
    (tmp_path / "b1.manifest.json").write_text(
        json.dumps(
            {
                "archive_filename": "b1.dump",
                "file_size_bytes": 3,
                "sha256": sha,
                "status": "completed",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError, match="pg_restore"):
        verify_backup_integrity(archive_path=archive)


def test_verify_rejects_checksum_mismatch_and_succeeds_with_valid_toc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    archive = tmp_path / "vf_test.dump"
    archive.write_bytes(b"archive-payload")
    sha = hashlib.sha256(b"archive-payload").hexdigest()
    manifest = tmp_path / "vf_test.manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "backup_id": "vf_test",
                "created_at_utc": "2026-12-13T00:00:00+00:00",
                "archive_filename": "vf_test.dump",
                "archive_format": "custom",
                "database": "db.internal:5432/vectorforge",
                "pg_dump_version": "pg_dump 17.2",
                "file_size_bytes": len(b"archive-payload"),
                "sha256": sha,
                "alembic_revision": "04e499ce2ac0",
                "status": "completed",
            }
        ),
        encoding="utf-8",
    )
    fake_restore = tmp_path / "pg_restore"
    fake_restore.write_text("", encoding="utf-8")

    monkeypatch.setattr(
        verify_mod.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd,
            0,
            stdout="; Archive header\n1; 0 TABLE public tenants vectorforge\n2; 0 TABLE public vectors vectorforge\n",
            stderr="",
        ),
    )

    result = run_verified_backup_check(
        archive_path=archive,
        pg_restore_bin=fake_restore,
        restore=False,
    )
    assert result.sha256 == sha
    assert result.toc_entry_count == 2
    assert result.restore_drill_status == "NOT VERIFIED"

    # Corrupt archive -> SHA-256 / size mismatch rejection
    archive.write_bytes(b"corrupted-paylo")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_backup_integrity(
            archive_path=archive, pg_restore_bin=fake_restore
        )


def test_restore_target_validation_rejects_unsafe_targets_and_url_matches() -> None:
    for unsafe_db in (
        "vectorforge",
        "vectorforge_test",
        "agentflow",
        "agentflow_prod",
        "asciidoc",
        "asciidoc_dev",
        "postgres",
        "template0",
        "template1",
        "custom_db",
        "vectorforge_restore_test_",
    ):
        with pytest.raises(ValueError):
            validate_restore_target_url(
                f"postgresql+psycopg://u:p@localhost:5435/{unsafe_db}",
                confirm_target_name=unsafe_db,
            )

    safe_target = "postgresql+psycopg://u:p@127.0.0.1:5435/vectorforge_restore_test_ab12"
    with pytest.raises(ValueError, match="DATABASE_URL"):
        validate_restore_target_url(
            safe_target,
            confirm_target_name="vectorforge_restore_test_ab12",
            dev_database_url="postgresql+psycopg://other:pw@localhost:5435/vectorforge_restore_test_ab12",
        )
    with pytest.raises(ValueError, match="TEST_DATABASE_URL"):
        validate_restore_target_url(
            safe_target,
            confirm_target_name="vectorforge_restore_test_ab12",
            test_database_url=safe_target,
        )
    with pytest.raises(ValueError, match="confirm-restore-target"):
        validate_restore_target_url(
            safe_target,
            confirm_target_name="wrong_name",
        )


def test_restore_requires_confirmation_and_refuses_non_empty_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    archive = tmp_path / "vf_test.dump"
    archive.write_bytes(b"payload")
    (tmp_path / "vf_test.manifest.json").write_text(
        json.dumps(
            {
                "archive_filename": "vf_test.dump",
                "file_size_bytes": 7,
                "sha256": hashlib.sha256(b"payload").hexdigest(),
                "status": "completed",
                "alembic_revision": "04e499ce2ac0",
            }
        ),
        encoding="utf-8",
    )
    fake_restore = tmp_path / "pg_restore"
    fake_restore.write_text("", encoding="utf-8")

    monkeypatch.setattr(
        verify_mod.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="1; 0 TABLE public tenants postgres\n", stderr=""
        ),
    )

    with pytest.raises(ValueError, match="confirm-restore-target"):
        run_verified_backup_check(
            archive_path=archive,
            pg_restore_bin=fake_restore,
            restore=True,
            confirm_restore_target=None,
        )

    def _refuse_non_empty(_url, *, expect_empty: bool):
        assert expect_empty is True
        raise RuntimeError("Refusing to restore into non-empty target database.")

    monkeypatch.setattr(
        verify_mod, "_ensure_empty_target_and_inspect", _refuse_non_empty
    )

    with pytest.raises(RuntimeError, match="non-empty target"):
        run_verified_backup_check(
            archive_path=archive,
            pg_restore_bin=fake_restore,
            restore=True,
            confirm_restore_target="vectorforge_restore_test_1234",
            restore_target_url="postgresql+psycopg://u:p@127.0.0.1:5435/vectorforge_restore_test_1234",
        )


def test_restore_never_passes_clean_or_create_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    archive = tmp_path / "vf_test.dump"
    archive.write_bytes(b"payload")
    (tmp_path / "vf_test.manifest.json").write_text(
        json.dumps(
            {
                "archive_filename": "vf_test.dump",
                "file_size_bytes": 7,
                "sha256": hashlib.sha256(b"payload").hexdigest(),
                "status": "completed",
                "alembic_revision": "04e499ce2ac0",
            }
        ),
        encoding="utf-8",
    )
    fake_restore = tmp_path / "pg_restore"
    fake_restore.write_text("", encoding="utf-8")

    invoked_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs):
        invoked_cmds.append(cmd)
        if "--list" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="1; 0 TABLE public tenants postgres\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(verify_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        verify_mod,
        "_ensure_empty_target_and_inspect",
        lambda _url, *, expect_empty: None if expect_empty else "04e499ce2ac0",
    )

    result = run_verified_backup_check(
        archive_path=archive,
        pg_restore_bin=fake_restore,
        restore=True,
        confirm_restore_target="vectorforge_restore_test_safe99",
        restore_target_url="postgresql+psycopg://u:RestoreSecret99@127.0.0.1:5435/vectorforge_restore_test_safe99",
    )
    assert result.restore_drill_status == "VERIFIED"
    assert result.restored_alembic_revision == "04e499ce2ac0"

    restore_cmd = invoked_cmds[1]
    assert "--clean" not in restore_cmd
    assert "--create" not in restore_cmd
    assert "--exit-on-error" in restore_cmd
    assert "--single-transaction" in restore_cmd
    assert all("RestoreSecret99" not in arg for arg in restore_cmd)
