import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

BACKUP_DATABASE_URL_ENV_VAR = "VECTORFORGE_BACKUP_DATABASE_URL"
BACKUP_DIR_ENV_VAR = "VECTORFORGE_BACKUP_DIR"

_ALLOWED_PG_SCHEMES = frozenset({"postgresql", "postgresql+psycopg"})
_SAFE_OS_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "SystemRoot",
    "COMSPEC",
    "ComSpec",
    "TEMP",
    "TMP",
    "WINDIR",
    "windir",
)


@dataclass(frozen=True, slots=True)
class BackupManifest:
    """Sanitized metadata describing one logical PostgreSQL custom backup."""

    backup_id: str
    created_at_utc: str
    archive_filename: str
    archive_format: str
    database: str
    pg_dump_version: str
    file_size_bytes: int
    sha256: str
    alembic_revision: str | None
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "backup_id": self.backup_id,
            "created_at_utc": self.created_at_utc,
            "archive_filename": self.archive_filename,
            "archive_format": self.archive_format,
            "database": self.database,
            "pg_dump_version": self.pg_dump_version,
            "file_size_bytes": self.file_size_bytes,
            "sha256": self.sha256,
            "alembic_revision": self.alembic_revision,
            "status": self.status,
        }


def parse_postgres_url(
    raw_url: object,
    *,
    env_var_name: str,
) -> URL:
    """Validate a PostgreSQL connection URL without exposing credentials."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError(f"{env_var_name} must be configured explicitly.")
    if raw_url != raw_url.strip():
        raise ValueError(
            f"{env_var_name} must not have leading or trailing whitespace."
        )

    lowered = raw_url.lower()
    if not lowered.startswith(("postgresql+psycopg://", "postgresql://")):
        raise ValueError(
            f"{env_var_name} must use 'postgresql+psycopg://' or 'postgresql://'."
        )

    try:
        parsed = make_url(raw_url)
    except Exception as exc:
        raise ValueError(
            f"{env_var_name} is not a valid PostgreSQL connection URL."
        ) from exc

    if parsed.drivername not in _ALLOWED_PG_SCHEMES:
        raise ValueError(
            f"{env_var_name} must use a supported PostgreSQL scheme."
        )
    if not parsed.host or not parsed.database:
        raise ValueError(
            f"{env_var_name} must include both host and database name."
        )
    if not parsed.username:
        raise ValueError(f"{env_var_name} must include a database username.")

    return parsed


def sanitize_database_target(parsed: URL) -> str:
    """Return a non-secret ``host:port/database`` label."""
    port = parsed.port if parsed.port is not None else 5432
    return f"{parsed.host}:{port}/{parsed.database}"


def get_backup_database_url(
    env_var: str = BACKUP_DATABASE_URL_ENV_VAR,
) -> URL:
    """Resolve and validate the explicit backup source URL without fallback."""
    raw = os.getenv(env_var)
    return parse_postgres_url(raw, env_var_name=env_var)


def build_pg_subprocess_env(parsed: URL) -> dict[str, str]:
    """Construct a minimal child environment carrying credentials out of argv."""
    child_env: dict[str, str] = {}
    for key in _SAFE_OS_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            child_env[key] = val

    if parsed.password:
        child_env["PGPASSWORD"] = parsed.password

    sslmode = parsed.query.get("sslmode") if parsed.query else None
    if isinstance(sslmode, str) and sslmode:
        child_env["PGSSLMODE"] = sslmode

    return child_env


def compute_file_sha256(path: Path) -> str:
    """Compute hex SHA-256 checksum for a file via streaming reads."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def resolve_pg_binary(
    binary_name: str,
    explicit_path: str | Path | None = None,
) -> str:
    """Locate ``pg_dump`` or ``pg_restore`` safely without shell expansion."""
    if explicit_path is not None:
        candidate = Path(explicit_path)
        if not candidate.is_file():
            raise FileNotFoundError(
                f"PostgreSQL client tool not found at: {candidate}"
            )
        return str(candidate)

    resolved = shutil.which(binary_name)
    if resolved is None:
        raise FileNotFoundError(
            f"'{binary_name}' executable was not found in PATH."
        )
    return resolved


def _read_alembic_revision(parsed: URL) -> str | None:
    sa_url = (
        parsed.set(drivername="postgresql+psycopg")
        if parsed.drivername == "postgresql"
        else parsed
    )
    engine = create_engine(sa_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar_one_or_none()
            return str(row) if row is not None else None
    except SQLAlchemyError:
        return None
    finally:
        engine.dispose()


def _validate_output_dir(output_dir: Path, *, allow_backend_dir: bool) -> Path:
    resolved = output_dir.resolve()
    backend_root = Path(__file__).resolve().parents[1]
    protected_dirs = (
        backend_root / "app",
        backend_root / "alembic",
        backend_root / "scripts",
        backend_root / "tests",
    )
    if not allow_backend_dir and any(
        resolved == p or p in resolved.parents for p in protected_dirs
    ):
        raise ValueError(
            "Backup destination cannot be inside backend source directories."
        )
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def create_postgres_backup(
    *,
    output_dir: Path,
    source_url: URL | None = None,
    pg_dump_bin: str | Path | None = None,
    allow_backend_dir: bool = False,
) -> tuple[Path, Path, BackupManifest]:
    """Run ``pg_dump`` custom backup with atomic file finalization and SHA-256."""
    parsed = source_url or get_backup_database_url()
    target_dir = _validate_output_dir(
        output_dir, allow_backend_dir=allow_backend_dir
    )
    dump_exe = resolve_pg_binary("pg_dump", pg_dump_bin)

    now = datetime.now(UTC)
    backup_id = f"vf_pg_{now.strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(4)}"
    archive_path = target_dir / f"{backup_id}.dump"
    manifest_path = target_dir / f"{backup_id}.manifest.json"
    tmp_archive_path = target_dir / f".{backup_id}.dump.tmp"
    tmp_manifest_path = target_dir / f".{backup_id}.manifest.json.tmp"

    if archive_path.exists() or manifest_path.exists():
        raise FileExistsError(
            f"Refusing to overwrite existing backup artifact for '{backup_id}'."
        )

    child_env = build_pg_subprocess_env(parsed)

    version_proc = subprocess.run(
        [dump_exe, "--version"],
        capture_output=True,
        text=True,
        check=True,
        env=child_env,
    )
    pg_dump_version = version_proc.stdout.strip() or "unknown"

    port = parsed.port if parsed.port is not None else 5432
    dump_cmd = [
        dump_exe,
        "--format=custom",
        "--no-password",
        f"--host={parsed.host}",
        f"--port={port}",
        f"--username={parsed.username}",
        f"--dbname={parsed.database}",
        f"--file={tmp_archive_path}",
    ]

    try:
        proc = subprocess.run(
            dump_cmd,
            check=False,
            capture_output=True,
            text=True,
            env=child_env,
        )
        if proc.returncode != 0:
            stderr_summary = (proc.stderr or "").strip() or "pg_dump failed"
            raise RuntimeError(
                f"pg_dump exited with code {proc.returncode}: {stderr_summary}"
            )
        if not tmp_archive_path.is_file() or tmp_archive_path.stat().st_size == 0:
            raise RuntimeError("pg_dump produced an empty or missing archive.")

        os.replace(tmp_archive_path, archive_path)
    except BaseException:
        if tmp_archive_path.exists():
            tmp_archive_path.unlink(missing_ok=True)
        if archive_path.exists():
            archive_path.unlink(missing_ok=True)
        raise

    checksum = compute_file_sha256(archive_path)
    size_bytes = archive_path.stat().st_size
    alembic_rev = _read_alembic_revision(parsed)

    manifest = BackupManifest(
        backup_id=backup_id,
        created_at_utc=now.isoformat(),
        archive_filename=archive_path.name,
        archive_format="custom",
        database=sanitize_database_target(parsed),
        pg_dump_version=pg_dump_version,
        file_size_bytes=size_bytes,
        sha256=checksum,
        alembic_revision=alembic_rev,
        status="completed",
    )

    try:
        tmp_manifest_path.write_text(
            json.dumps(manifest.to_dict(), indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_manifest_path, manifest_path)
    except BaseException:
        tmp_manifest_path.unlink(missing_ok=True)
        raise

    return archive_path, manifest_path, manifest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Create a verified logical PostgreSQL custom-format backup using "
            "VECTORFORGE_BACKUP_DATABASE_URL."
        ),
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help=(
            "Backup destination directory (or configure VECTORFORGE_BACKUP_DIR)."
        ),
    )
    parser.add_argument(
        "--pg-dump-bin",
        default=None,
        help="Optional explicit path to the pg_dump binary.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for PostgreSQL logical backups."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    raw_dir = args.output_dir or os.getenv(BACKUP_DIR_ENV_VAR)
    if not raw_dir or not raw_dir.strip():
        print(
            f"Error: Specify --output-dir or {BACKUP_DIR_ENV_VAR}.",
            file=sys.stderr,
        )
        return 2

    try:
        archive_path, manifest_path, manifest = create_postgres_backup(
            output_dir=Path(raw_dir),
            pg_dump_bin=args.pg_dump_bin,
        )
    except (
        ValueError,
        FileNotFoundError,
        FileExistsError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Backup completed: id={manifest.backup_id}")
    print(f"Source database: {manifest.database}")
    print(f"Tool version: {manifest.pg_dump_version}")
    print(f"Archive: {archive_path} ({manifest.file_size_bytes} bytes)")
    print(f"Manifest: {manifest_path}")
    print(f"SHA-256: {manifest.sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
