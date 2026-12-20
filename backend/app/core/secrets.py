import os
from pathlib import Path

DEFAULT_MAX_SECRET_FILE_BYTES = 16 * 1024


def resolve_env_or_file_secret(
    env_var: str,
    file_env_var: str,
    *,
    error_cls: type[Exception],
    max_bytes: int = DEFAULT_MAX_SECRET_FILE_BYTES,
) -> str | None:
    """Resolve a secret from either an env var or a bounded secret file."""
    direct_value = os.getenv(env_var)
    file_path_raw = os.getenv(file_env_var)

    has_direct = direct_value is not None and direct_value != ""
    has_file = file_path_raw is not None and file_path_raw != ""

    if has_direct and has_file:
        raise error_cls(
            f"Configure either '{env_var}' or '{file_env_var}', not both"
        )

    if file_path_raw is not None:
        file_path = file_path_raw.strip()
        if not file_path:
            raise error_cls(
                f"Environment variable '{file_env_var}' cannot be empty"
            )
        return _read_secret_file(
            Path(file_path),
            file_env_var=file_env_var,
            error_cls=error_cls,
            max_bytes=max_bytes,
        )

    return direct_value


def _read_secret_file(
    path: Path,
    *,
    file_env_var: str,
    error_cls: type[Exception],
    max_bytes: int,
) -> str:
    try:
        with path.open("rb") as handle:
            raw_bytes = handle.read(max_bytes + 1)
    except OSError as exc:
        raise error_cls(
            f"Secret file configured by '{file_env_var}' is unreadable"
        ) from exc

    if len(raw_bytes) > max_bytes:
        raise error_cls(
            f"Secret file configured by '{file_env_var}' exceeds maximum size"
        )

    if b"\x00" in raw_bytes:
        raise error_cls(
            f"Secret file configured by '{file_env_var}' contains invalid NUL bytes"
        )

    try:
        decoded = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise error_cls(
            f"Secret file configured by '{file_env_var}' must be valid UTF-8"
        ) from exc

    secret_value = decoded.rstrip("\r\n")
    if not secret_value or not secret_value.strip():
        raise error_cls(
            f"Secret file configured by '{file_env_var}' cannot be empty"
        )
    return secret_value
