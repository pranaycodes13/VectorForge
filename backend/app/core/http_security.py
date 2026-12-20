import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.redis import VALID_ENVIRONMENTS, get_environment

ALLOWED_HOSTS_ENV_VAR = "VECTORFORGE_ALLOWED_HOSTS"
CORS_ORIGINS_ENV_VAR = "VECTORFORGE_CORS_ORIGINS"
DOCS_ENABLED_ENV_VAR = "VECTORFORGE_DOCS_ENABLED"
TRUSTED_PROXY_CIDRS_ENV_VAR = "VECTORFORGE_TRUSTED_PROXY_CIDRS"

TrustedProxyNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

STRICT_ENVIRONMENTS: frozenset[str] = frozenset({"staging", "production"})
DEFAULT_LOCAL_ALLOWED_HOSTS: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "testserver",
)

CORS_ALLOW_METHODS: tuple[str, ...] = ("GET", "POST", "DELETE", "OPTIONS")
CORS_ALLOW_HEADERS: tuple[str, ...] = (
    "Authorization",
    "Content-Type",
    "X-Request-ID",
)
CORS_EXPOSE_HEADERS: tuple[str, ...] = (
    "X-Request-ID",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Reset",
    "Retry-After",
)

_HOSTNAME_PATTERN = re.compile(
    r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$"
)
_IPV4_LIKE_PATTERN = re.compile(r"^\d+(?:\.\d+)*$")
_TRUTHY_VALUES: frozenset[str] = frozenset({"true", "1", "yes", "on"})
_FALSY_VALUES: frozenset[str] = frozenset({"false", "0", "no", "off"})


@dataclass(frozen=True, slots=True)
class HttpSecuritySettings:
    """Validated HTTP host, CORS, proxy-trust, and OpenAPI docs configuration."""

    allowed_hosts: tuple[str, ...]
    cors_origins: tuple[str, ...]
    docs_enabled: bool
    trusted_proxy_cidrs: tuple[TrustedProxyNetwork, ...] = ()


def _resolve_environment(environment: str | None) -> str:
    if environment is None:
        return get_environment()
    normalized = environment.strip().lower()
    if normalized not in VALID_ENVIRONMENTS:
        allowed = ", ".join(sorted(VALID_ENVIRONMENTS))
        raise ValueError(
            f"Unsupported VECTORFORGE_ENVIRONMENT value '{environment}'. "
            f"Expected one of: {allowed}."
        )
    return normalized


def _validate_single_host(entry: str) -> str:
    if "*" in entry:
        raise ValueError(
            "Wildcard '*' is not allowed in VECTORFORGE_ALLOWED_HOSTS."
        )
    if any(ch.isspace() for ch in entry):
        raise ValueError(
            f"Invalid host entry '{entry}' in VECTORFORGE_ALLOWED_HOSTS: "
            "whitespace is not allowed."
        )
    if "://" in entry or "/" in entry or "?" in entry or "#" in entry or "@" in entry:
        raise ValueError(
            f"Invalid host entry '{entry}' in VECTORFORGE_ALLOWED_HOSTS: "
            "must be a bare hostname or IP address without scheme, path, or credentials."
        )
    if entry.startswith("[") and entry.endswith("]"):
        try:
            ipaddress.ip_address(entry[1:-1])
        except ValueError as exc:
            raise ValueError(
                f"Invalid IPv6 host entry '{entry}' in VECTORFORGE_ALLOWED_HOSTS."
            ) from exc
        return entry.lower()
    if ":" in entry:
        raise ValueError(
            f"Invalid host entry '{entry}' in VECTORFORGE_ALLOWED_HOSTS: "
            "do not include a port number."
        )
    if _IPV4_LIKE_PATTERN.fullmatch(entry):
        try:
            ipaddress.ip_address(entry)
        except ValueError as exc:
            raise ValueError(
                f"Invalid IPv4 host entry '{entry}' in VECTORFORGE_ALLOWED_HOSTS."
            ) from exc
        return entry
    if len(entry) > 253 or not _HOSTNAME_PATTERN.fullmatch(entry):
        raise ValueError(
            f"Invalid host entry '{entry}' in VECTORFORGE_ALLOWED_HOSTS."
        )
    return entry.lower()


def parse_allowed_hosts(
    raw_hosts: str | None = None,
    *,
    environment: str | None = None,
) -> tuple[str, ...]:
    """Parse and validate TrustedHostMiddleware allowed host entries."""
    env = _resolve_environment(environment)
    value = os.getenv(ALLOWED_HOSTS_ENV_VAR) if raw_hosts is None else raw_hosts

    if value is None or not value.strip():
        if env in STRICT_ENVIRONMENTS:
            raise ValueError(
                f"{ALLOWED_HOSTS_ENV_VAR} must be explicitly configured when "
                f"VECTORFORGE_ENVIRONMENT is '{env}'."
            )
        return DEFAULT_LOCAL_ALLOWED_HOSTS

    parts = [part.strip() for part in value.split(",")]
    if any(not part for part in parts):
        raise ValueError(
            f"{ALLOWED_HOSTS_ENV_VAR} must not contain empty host entries."
        )

    validated = [_validate_single_host(part) for part in parts]
    return tuple(dict.fromkeys(validated))


def _validate_single_cors_origin(entry: str, *, env: str) -> str:
    if "*" in entry:
        raise ValueError(
            "Wildcard '*' is not allowed in VECTORFORGE_CORS_ORIGINS."
        )
    if any(ch.isspace() for ch in entry):
        raise ValueError(
            f"Invalid origin '{entry}' in VECTORFORGE_CORS_ORIGINS."
        )

    parsed = urlsplit(entry)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(
            f"Invalid origin '{entry}' in VECTORFORGE_CORS_ORIGINS: "
            "scheme must be 'http' or 'https'."
        )
    if env in STRICT_ENVIRONMENTS and scheme != "https":
        raise ValueError(
            f"Insecure origin '{entry}' in VECTORFORGE_CORS_ORIGINS is not "
            f"allowed when VECTORFORGE_ENVIRONMENT is '{env}'; use 'https://'."
        )
    if (
        not parsed.netloc
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            f"Invalid origin '{entry}' in VECTORFORGE_CORS_ORIGINS: "
            "expected 'scheme://host[:port]' with no path, query, or credentials."
        )

    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(
            f"Invalid port in origin '{entry}' in VECTORFORGE_CORS_ORIGINS."
        ) from exc

    return f"{scheme}://{parsed.netloc.lower()}"


def parse_cors_origins(
    raw_origins: str | None = None,
    *,
    environment: str | None = None,
) -> tuple[str, ...]:
    """Parse and validate optional CORSMiddleware allowed origins."""
    env = _resolve_environment(environment)
    value = os.getenv(CORS_ORIGINS_ENV_VAR) if raw_origins is None else raw_origins

    if value is None or not value.strip():
        return ()

    parts = [part.strip() for part in value.split(",")]
    if any(not part for part in parts):
        raise ValueError(
            f"{CORS_ORIGINS_ENV_VAR} must not contain empty origin entries."
        )

    validated = [_validate_single_cors_origin(part, env=env) for part in parts]
    return tuple(dict.fromkeys(validated))


def are_docs_enabled(
    raw_value: str | None = None,
    *,
    environment: str | None = None,
) -> bool:
    """Determine whether OpenAPI, Swagger UI, and ReDoc routes are exposed."""
    env = _resolve_environment(environment)
    value = os.getenv(DOCS_ENABLED_ENV_VAR) if raw_value is None else raw_value

    if value is None or not value.strip():
        return env not in STRICT_ENVIRONMENTS

    normalized = value.strip().lower()
    if normalized in _TRUTHY_VALUES:
        return True
    if normalized in _FALSY_VALUES:
        return False

    raise ValueError(
        f"Invalid {DOCS_ENABLED_ENV_VAR} value '{value}'. "
        "Expected true or false."
    )


def parse_trusted_proxy_cidrs(
    raw_cidrs: str | None = None,
    *,
    environment: str | None = None,
) -> tuple[TrustedProxyNetwork, ...]:
    """Parse and validate trusted reverse-proxy IP addresses or CIDR ranges."""
    env = _resolve_environment(environment)
    value = (
        os.getenv(TRUSTED_PROXY_CIDRS_ENV_VAR)
        if raw_cidrs is None
        else raw_cidrs
    )

    if value is None or not value.strip():
        if env in STRICT_ENVIRONMENTS:
            raise ValueError(
                f"{TRUSTED_PROXY_CIDRS_ENV_VAR} must be explicitly configured "
                f"when VECTORFORGE_ENVIRONMENT is '{env}'."
            )
        return ()

    parts = [part.strip() for part in value.split(",")]
    if any(not part for part in parts):
        raise ValueError(
            f"{TRUSTED_PROXY_CIDRS_ENV_VAR} must not contain empty entries."
        )

    networks: list[TrustedProxyNetwork] = []
    for part in parts:
        if "*" in part:
            raise ValueError(
                f"Wildcard '*' is not allowed in {TRUSTED_PROXY_CIDRS_ENV_VAR}."
            )
        if any(ch.isspace() for ch in part):
            raise ValueError(
                f"Invalid CIDR/IP entry '{part}' in {TRUSTED_PROXY_CIDRS_ENV_VAR}."
            )
        try:
            network = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise ValueError(
                f"Invalid CIDR/IP entry '{part}' in {TRUSTED_PROXY_CIDRS_ENV_VAR}."
            ) from exc
        networks.append(network)

    return tuple(dict.fromkeys(networks))


def get_http_security_settings(
    *,
    environment: str | None = None,
) -> HttpSecuritySettings:
    """Resolve and validate HTTP hardening configuration from environment."""
    env = _resolve_environment(environment)
    return HttpSecuritySettings(
        allowed_hosts=parse_allowed_hosts(environment=env),
        cors_origins=parse_cors_origins(environment=env),
        docs_enabled=are_docs_enabled(environment=env),
        trusted_proxy_cidrs=parse_trusted_proxy_cidrs(environment=env),
    )
