import shutil
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from scripts.backup_postgres import (
    create_postgres_backup,
    parse_postgres_url,
    sanitize_database_target,
)
from scripts.bootstrap_tenant import bootstrap_tenant
from scripts.verify_postgres_backup import run_verified_backup_check
from tests.isolation import get_validated_test_database_url

_PG18_BIN_DIR = Path(r"C:\Program Files\PostgreSQL\18\bin")


def _find_pg_tool(tool_name: str) -> Path | None:
    on_path = shutil.which(tool_name)
    if on_path:
        return Path(on_path)
    candidate = _PG18_BIN_DIR / f"{tool_name}.exe"
    if candidate.is_file():
        return candidate
    return None


def test_real_logical_backup_and_toc_verification_of_isolated_test_db(
    pg_session_factory: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    pg_dump_bin = _find_pg_tool("pg_dump")
    pg_restore_bin = _find_pg_tool("pg_restore")
    if pg_dump_bin is None or pg_restore_bin is None:
        pytest.skip("pg_dump/pg_restore binaries are unavailable on this host")

    raw_test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    parsed_test_url = parse_postgres_url(
        raw_test_db_url, env_var_name="TEST_DATABASE_URL"
    )
    assert parsed_test_url.database in {
        "vectorforge_test",
        "vectorforge_restore_test_int_pytest",
    }

    # Seed isolated test DB row to confirm real table/data archival.
    bootstrap_tenant(
        "backup-test-ws", "k1", session_factory=pg_session_factory
    )

    archive_path, manifest_path, manifest = create_postgres_backup(
        output_dir=tmp_path,
        source_url=parsed_test_url,
        pg_dump_bin=pg_dump_bin,
    )

    assert archive_path.is_file()
    assert manifest_path.is_file()
    assert manifest.database == sanitize_database_target(parsed_test_url)
    assert manifest.alembic_revision is not None

    # Verify password from TEST_DATABASE_URL never appears in manifest text.
    parsed_sa = make_url(raw_test_db_url)
    manifest_text = manifest_path.read_text(encoding="utf-8")
    if parsed_sa.password:
        assert parsed_sa.password not in manifest_text

    # Non-destructive verification only: SHA-256 + pg_restore --list (restore drill NOT executed).
    verification = run_verified_backup_check(
        archive_path=archive_path,
        manifest_path=manifest_path,
        pg_restore_bin=pg_restore_bin,
        restore=False,
    )
    assert verification.sha256 == manifest.sha256
    assert verification.toc_entry_count > 0
    assert verification.restore_drill_status == "NOT VERIFIED"
