import math
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.database_monitor import instrument_engine
from app.core.exceptions import StorageError
from app.core.secrets import resolve_env_or_file_secret

_PROJECT_ROOT = Path(__file__).resolve().parents[3]

DEFAULT_DB_POOL_SIZE = 5
DEFAULT_DB_MAX_OVERFLOW = 10
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 30.0
DEFAULT_DB_POOL_RECYCLE_SECONDS = 1800
DEFAULT_DB_STATEMENT_TIMEOUT_MS = 30000
DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS = 60000


def _load_project_dotenv() -> None:
    dotenv_path = _PROJECT_ROOT / ".env"
    if dotenv_path.is_file():
        load_dotenv(dotenv_path=dotenv_path, override=False)


def _validate_int_min(name: str, value: object, min_value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer >= {min_value}")
    if value < min_value:
        raise ValueError(f"{name} must be an integer >= {min_value}")
    return value


def _validate_positive_finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a positive finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{name} must be a positive finite number")
    return numeric


def _parse_env_int(env_var: str, default: int, *, min_value: int) -> int:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{env_var} must be an integer >= {min_value}")
    try:
        parsed = int(stripped)
    except ValueError as exc:
        raise ValueError(
            f"{env_var} must be an integer >= {min_value}"
        ) from exc
    return _validate_int_min(env_var, parsed, min_value)


def _parse_env_positive_float(env_var: str, default: float) -> float:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{env_var} must be a positive finite number")
    try:
        parsed = float(stripped)
    except ValueError as exc:
        raise ValueError(
            f"{env_var} must be a positive finite number"
        ) from exc
    return _validate_positive_finite(env_var, parsed)


@dataclass(frozen=True, slots=True)
class DatabaseConfig:
    """Validated PostgreSQL connection-pool and timeout settings."""

    pool_size: int = DEFAULT_DB_POOL_SIZE
    max_overflow: int = DEFAULT_DB_MAX_OVERFLOW
    pool_timeout: float = DEFAULT_DB_POOL_TIMEOUT_SECONDS
    statement_timeout_ms: int = DEFAULT_DB_STATEMENT_TIMEOUT_MS
    idle_in_transaction_timeout_ms: int = (
        DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS
    )

    def __post_init__(self) -> None:
        _validate_int_min("pool_size", self.pool_size, 1)
        _validate_int_min("max_overflow", self.max_overflow, 0)
        object.__setattr__(
            self,
            "pool_timeout",
            _validate_positive_finite("pool_timeout", self.pool_timeout),
        )
        _validate_int_min(
            "statement_timeout_ms",
            self.statement_timeout_ms,
            1,
        )
        _validate_int_min(
            "idle_in_transaction_timeout_ms",
            self.idle_in_transaction_timeout_ms,
            1,
        )

    @property
    def max_connections(self) -> int:
        """Maximum theoretical connections opened by a single app process."""
        return self.pool_size + self.max_overflow

    @classmethod
    def from_env(cls) -> "DatabaseConfig":
        """Load and validate PostgreSQL pool and timeout settings."""
        _load_project_dotenv()
        return cls(
            pool_size=_parse_env_int(
                "VECTORFORGE_DB_POOL_SIZE",
                DEFAULT_DB_POOL_SIZE,
                min_value=1,
            ),
            max_overflow=_parse_env_int(
                "VECTORFORGE_DB_MAX_OVERFLOW",
                DEFAULT_DB_MAX_OVERFLOW,
                min_value=0,
            ),
            pool_timeout=_parse_env_positive_float(
                "VECTORFORGE_DB_POOL_TIMEOUT_SECONDS",
                DEFAULT_DB_POOL_TIMEOUT_SECONDS,
            ),
            statement_timeout_ms=_parse_env_int(
                "VECTORFORGE_DB_STATEMENT_TIMEOUT_MS",
                DEFAULT_DB_STATEMENT_TIMEOUT_MS,
                min_value=1,
            ),
            idle_in_transaction_timeout_ms=_parse_env_int(
                "VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS",
                DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS,
                min_value=1,
            ),
        )


def get_database_url(env_var: str = "DATABASE_URL") -> str:
    """Resolve the PostgreSQL connection URL from env or '<env_var>_FILE'."""
    _load_project_dotenv()

    database_url = resolve_env_or_file_secret(
        env_var,
        f"{env_var}_FILE",
        error_cls=StorageError,
    )
    if not database_url:
        raise StorageError(
            f"Environment variable '{env_var}' is not configured"
        )

    if not database_url.startswith("postgresql+psycopg://"):
        raise StorageError(
            "DATABASE_URL must use the 'postgresql+psycopg://' driver"
        )

    return database_url


def create_db_engine(
    database_url: str | None = None,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
    pool_timeout: float | None = None,
    pool_recycle: int = DEFAULT_DB_POOL_RECYCLE_SECONDS,
    statement_timeout_ms: int | None = None,
    idle_in_transaction_timeout_ms: int | None = None,
    echo: bool = False,
) -> Engine:
    """Create a pooled synchronous SQLAlchemy engine for Psycopg 3."""
    _load_project_dotenv()
    config = DatabaseConfig(
        pool_size=(
            _parse_env_int(
                "VECTORFORGE_DB_POOL_SIZE",
                DEFAULT_DB_POOL_SIZE,
                min_value=1,
            )
            if pool_size is None
            else pool_size
        ),
        max_overflow=(
            _parse_env_int(
                "VECTORFORGE_DB_MAX_OVERFLOW",
                DEFAULT_DB_MAX_OVERFLOW,
                min_value=0,
            )
            if max_overflow is None
            else max_overflow
        ),
        pool_timeout=(
            _parse_env_positive_float(
                "VECTORFORGE_DB_POOL_TIMEOUT_SECONDS",
                DEFAULT_DB_POOL_TIMEOUT_SECONDS,
            )
            if pool_timeout is None
            else pool_timeout
        ),
        statement_timeout_ms=(
            _parse_env_int(
                "VECTORFORGE_DB_STATEMENT_TIMEOUT_MS",
                DEFAULT_DB_STATEMENT_TIMEOUT_MS,
                min_value=1,
            )
            if statement_timeout_ms is None
            else statement_timeout_ms
        ),
        idle_in_transaction_timeout_ms=(
            _parse_env_int(
                "VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS",
                DEFAULT_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS,
                min_value=1,
            )
            if idle_in_transaction_timeout_ms is None
            else idle_in_transaction_timeout_ms
        ),
    )
    url = database_url or get_database_url()
    connect_args = {
        "options": (
            f"-c statement_timeout={config.statement_timeout_ms} "
            "-c idle_in_transaction_session_timeout="
            f"{config.idle_in_transaction_timeout_ms}"
        )
    }
    return create_engine(
        url,
        pool_size=config.pool_size,
        max_overflow=config.max_overflow,
        pool_timeout=config.pool_timeout,
        pool_recycle=pool_recycle,
        pool_pre_ping=True,
        connect_args=connect_args,
        echo=echo,
    )


def create_session_factory(
    engine: Engine | None = None,
) -> sessionmaker[Session]:
    """Create a SQLAlchemy sessionmaker bound to the provided engine."""
    target_engine = engine or get_default_engine()
    return sessionmaker(
        bind=target_engine,
        autoflush=False,
        expire_on_commit=False,
    )


@lru_cache(maxsize=1)
def get_default_engine() -> Engine:
    """Return the lazily initialized process-wide SQLAlchemy engine."""
    engine = create_db_engine()
    instrument_engine(engine)
    return engine


@lru_cache(maxsize=1)
def get_default_session_factory() -> sessionmaker[Session]:
    """Return the lazily initialized process-wide session factory."""
    return create_session_factory(get_default_engine())


@contextmanager
def session_scope(
    session_factory: sessionmaker[Session] | None = None,
) -> Iterator[Session]:
    """Provide a transactional database session scope."""
    factory = session_factory or get_default_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """Yield a database session and ensure it is closed afterwards."""
    factory = get_default_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()


def check_database_health(engine: Engine | None = None) -> bool:
    """Verify PostgreSQL connectivity by executing a lightweight query."""
    target_engine = engine or get_default_engine()
    try:
        with target_engine.connect() as connection:
            result = connection.execute(text("SELECT 1")).scalar_one()
        return result == 1
    except SQLAlchemyError:
        return False
