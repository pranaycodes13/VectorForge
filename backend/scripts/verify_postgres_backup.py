import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from scripts.backup_postgres import (
    build_pg_subprocess_env,
    compute_file_sha256,
    parse_postgres_url,
    resolve_pg_binary,
    sanitize_database_target,
)

RESTORE_TEST_DATABASE_URL_ENV_VAR = "VECTORFORGE_RESTORE_TEST_DATABASE_URL"

_RESTORE_TARGET_NAME_RE = re.compile(
    r"^vectorforge_restore_test_[a-z0-9_]{4,32}$"
)
_FORBIDDEN_RESTORE_DBS = frozenset(
    {
        "vectorforge",
        "vectorforge_test",
        "agentflow",
        "asciidoc",
        "postgres",
        "template0",
        "template1",
    }
)


@dataclass(frozen=True, slots=True)
class BackupVerificationResult:
    """Summary of archive verification and optional isolated restore drill."""

    archive_path: Path
    manifest_path: Path
    sha256: str
    toc_entry_count: int
    restore_drill_status: str
    restored_target: str | None = None
    restored_alembic_revision: str | None = None


def _default_manifest_path(archive_path: Path) -> Path:
    return archive_path.with_suffix(".manifest.json")


def _normalized_endpoint(parsed: URL) -> tuple[str, int, str]:
    host = (parsed.host or "").strip().lower()
    if host in {"localhost", "::1"}:
        host = "127.0.0.1"
    port = parsed.port if parsed.port is not None else 5432
    return host, port, (parsed.database or "").strip()


def validate_restore_target_url(
    raw_url: object,
    *,
    confirm_target_name: str,
    dev_database_url: object | None = None,
    test_database_url: object | None = None,
) -> URL:
    """Strictly validate an isolated, empty disposable restore target DB URL."""
    parsed = parse_postgres_url(
        raw_url, env_var_name=RESTORE_TEST_DATABASE_URL_ENV_VAR
    )
    db_name = parsed.database or ""

    lowered_db = db_name.lower()
    if lowered_db in _FORBIDDEN_RESTORE_DBS or lowered_db.startswith(
        ("agentflow", "asciidoc")
    ):
        raise ValueError(
            f"Refusing unsafe restore target database '{db_name}'."
        )

    if not _RESTORE_TARGET_NAME_RE.fullmatch(db_name):
        raise ValueError(
            f"Restore target database '{db_name}' must match "
            "'vectorforge_restore_test_<suffix>'."
        )

    if confirm_target_name != db_name:
        raise ValueError(
            "--confirm-restore-target must match the target database name exactly."
        )

    target_endpoint = _normalized_endpoint(parsed)
    for label, forbidden_raw in (
        ("DATABASE_URL", dev_database_url),
        ("TEST_DATABASE_URL", test_database_url),
    ):
        if isinstance(forbidden_raw, str) and forbidden_raw.strip():
            stripped_forbidden = forbidden_raw.strip()
            if str(raw_url).strip() == stripped_forbidden:
                raise ValueError(f"Restore target cannot match {label}.")
            try:
                forbidden_url = make_url(stripped_forbidden)
            except ArgumentError as exc:
                raise ValueError(
                    f"Unable to verify {label} isolation while validating restore target."
                ) from exc
            if _normalized_endpoint(forbidden_url) == target_endpoint:
                raise ValueError(
                    f"Restore target cannot match {label}."
                )

    return parsed


def verify_backup_integrity(
    *,
    archive_path: Path,
    manifest_path: Path | None = None,
    pg_restore_bin: str | Path | None = None,
) -> tuple[dict[str, object], str, int]:
    """Verify manifest linkage, SHA-256 checksum, and ``pg_restore --list``."""
    resolved_archive = archive_path.resolve()
    if not resolved_archive.is_file():
        raise FileNotFoundError(
            f"Backup archive not found: {resolved_archive}"
        )

    resolved_manifest = (
        manifest_path.resolve()
        if manifest_path is not None
        else _default_manifest_path(resolved_archive)
    )
    if not resolved_manifest.is_file():
        raise FileNotFoundError(
            f"Backup manifest not found: {resolved_manifest}"
        )

    manifest = json.loads(resolved_manifest.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise TypeError("Backup manifest must be a JSON object.")
    if manifest.get("status") != "completed":
        raise ValueError("Backup manifest status is not 'completed'.")
    if manifest.get("archive_filename") != resolved_archive.name:
        raise ValueError(
            "Manifest archive_filename does not match selected archive."
        )

    expected_size = manifest.get("file_size_bytes")
    actual_size = resolved_archive.stat().st_size
    if expected_size != actual_size:
        raise ValueError(
            f"Archive size mismatch: expected {expected_size}, got {actual_size}."
        )

    expected_sha = manifest.get("sha256")
    if not isinstance(expected_sha, str) or len(expected_sha) != 64:
        raise ValueError("Manifest contains invalid sha256 checksum.")
    actual_sha = compute_file_sha256(resolved_archive)
    if actual_sha != expected_sha.lower():
        raise ValueError("Backup SHA-256 checksum mismatch.")

    restore_exe = resolve_pg_binary("pg_restore", pg_restore_bin)
    list_proc = subprocess.run(
        [restore_exe, "--list", str(resolved_archive)],
        check=False,
        capture_output=True,
        text=True,
    )
    if list_proc.returncode != 0:
        stderr_summary = (list_proc.stderr or "").strip() or "pg_restore --list failed"
        raise RuntimeError(f"Archive TOC verification failed: {stderr_summary}")

    toc_lines = [
        line
        for line in (list_proc.stdout or "").splitlines()
        if line.strip() and not line.lstrip().startswith(";")
    ]
    if not toc_lines:
        raise RuntimeError("Backup archive table of contents is empty.")

    return manifest, actual_sha, len(toc_lines)


def _ensure_empty_target_and_inspect(
    target_url: URL,
    *,
    expect_empty: bool,
) -> str | None:
    sa_url = (
        target_url.set(drivername="postgresql+psycopg")
        if target_url.drivername == "postgresql"
        else target_url
    )
    engine = create_engine(sa_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            tables = conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' ORDER BY tablename"
                )
            ).scalars().all()
            if expect_empty:
                if tables:
                    raise RuntimeError(
                        "Refusing to restore into non-empty target database."
                    )
                return None

            required_tables = {
                "tenants",
                "api_keys",
                "collections",
                "vectors",
                "alembic_version",
            }
            missing = required_tables - set(tables)
            if missing:
                raise RuntimeError(
                    f"Restored database is missing expected tables: {sorted(missing)}"
                )
            rev = conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar_one_or_none()
            return str(rev) if rev is not None else None
    except SQLAlchemyError as exc:
        raise RuntimeError(
            "Failed to inspect restore target database."
        ) from exc
    finally:
        engine.dispose()


def run_verified_backup_check(
    *,
    archive_path: Path,
    manifest_path: Path | None = None,
    pg_restore_bin: str | Path | None = None,
    restore: bool = False,
    confirm_restore_target: str | None = None,
    restore_target_url: str | None = None,
) -> BackupVerificationResult:
    """Verify backup integrity and optionally restore into an isolated empty target."""
    manifest, actual_sha, toc_count = verify_backup_integrity(
        archive_path=archive_path,
        manifest_path=manifest_path,
        pg_restore_bin=pg_restore_bin,
    )
    resolved_manifest = (
        manifest_path.resolve()
        if manifest_path is not None
        else _default_manifest_path(archive_path.resolve())
    )

    if not restore:
        return BackupVerificationResult(
            archive_path=archive_path.resolve(),
            manifest_path=resolved_manifest,
            sha256=actual_sha,
            toc_entry_count=toc_count,
            restore_drill_status="NOT VERIFIED",
        )

    if not confirm_restore_target:
        raise ValueError(
            "--confirm-restore-target is required when --restore is specified."
        )

    raw_restore_url = (
        restore_target_url
        if restore_target_url is not None
        else os.getenv(RESTORE_TEST_DATABASE_URL_ENV_VAR)
    )
    target_url = validate_restore_target_url(
        raw_restore_url,
        confirm_target_name=confirm_restore_target,
        dev_database_url=os.getenv("DATABASE_URL"),
        test_database_url=os.getenv("TEST_DATABASE_URL"),
    )
    _ensure_empty_target_and_inspect(target_url, expect_empty=True)

    restore_exe = resolve_pg_binary("pg_restore", pg_restore_bin)
    child_env = build_pg_subprocess_env(target_url)
    port = target_url.port if target_url.port is not None else 5432
    restore_cmd = [
        restore_exe,
        "--format=custom",
        "--exit-on-error",
        "--single-transaction",
        "--no-password",
        f"--host={target_url.host}",
        f"--port={port}",
        f"--username={target_url.username}",
        f"--dbname={target_url.database}",
        str(archive_path.resolve()),
    ]
    proc = subprocess.run(
        restore_cmd,
        check=False,
        capture_output=True,
        text=True,
        env=child_env,
    )
    if proc.returncode != 0:
        stderr_summary = (proc.stderr or "").strip() or "pg_restore failed"
        raise RuntimeError(
            f"pg_restore exited with code {proc.returncode}: {stderr_summary}"
        )

    restored_rev = _ensure_empty_target_and_inspect(
        target_url, expect_empty=False
    )
    expected_rev = manifest.get("alembic_revision")
    if expected_rev is not None and restored_rev != expected_rev:
        raise RuntimeError(
            f"Alembic revision mismatch after restore: expected {expected_rev}, "
            f"got {restored_rev}."
        )

    return BackupVerificationResult(
        archive_path=archive_path.resolve(),
        manifest_path=resolved_manifest,
        sha256=actual_sha,
        toc_entry_count=toc_count,
        restore_drill_status="VERIFIED",
        restored_target=sanitize_database_target(target_url),
        restored_alembic_revision=restored_rev,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Verify VectorForge PostgreSQL backup checksum/TOC and optionally "
            "test restoring into an empty disposable target database."
        ),
    )
    parser.add_argument(
        "--archive",
        required=True,
        help="Path to the .dump archive file.",
    )
    parser.add_argument(
        "--manifest",
        default=None,
        help="Optional explicit path to the .manifest.json file.",
    )
    parser.add_argument(
        "--pg-restore-bin",
        default=None,
        help="Optional explicit path to the pg_restore binary.",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="Execute an isolated restore drill into VECTORFORGE_RESTORE_TEST_DATABASE_URL.",
    )
    parser.add_argument(
        "--confirm-restore-target",
        default=None,
        help="Exact target database name confirmation required with --restore.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for backup verification and isolated restore drills."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        result = run_verified_backup_check(
            archive_path=Path(args.archive),
            manifest_path=Path(args.manifest) if args.manifest else None,
            pg_restore_bin=args.pg_restore_bin,
            restore=args.restore,
            confirm_restore_target=args.confirm_restore_target,
        )
    except (
        ValueError,
        TypeError,
        FileNotFoundError,
        RuntimeError,
        json.JSONDecodeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Archive verified: {result.archive_path}")
    print(f"Manifest verified: {result.manifest_path}")
    print(f"SHA-256: {result.sha256}")
    print(f"TOC entries: {result.toc_entry_count}")
    print(f"Restore drill: {result.restore_drill_status}")
    if result.restored_target is not None:
        print(f"Restored target: {result.restored_target}")
        print(
            f"Restored Alembic revision: {result.restored_alembic_revision or 'none'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
