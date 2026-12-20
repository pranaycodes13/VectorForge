import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field

from app.core.exceptions import AuthenticationError

API_KEY_PREFIX = "vf_"
PUBLIC_ID_NUM_BYTES = 16
SECRET_NUM_BYTES = 32

_PUBLIC_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class IssuedApiKey:
    """Newly issued API key with secret fields hidden from repr."""

    public_id: str
    secret: str = field(repr=False)
    full_key: str = field(repr=False)
    key_hash: str


@dataclass(frozen=True, slots=True)
class ParsedApiKey:
    """Parsed bearer API key components with secret hidden from repr."""

    public_id: str
    secret: str = field(repr=False)


def hash_api_secret(secret: str) -> str:
    """Compute the lowercase SHA-256 hex digest of an API key secret."""
    if not isinstance(secret, str) or not secret or not secret.strip():
        raise ValueError("API secret must be a non-empty string")
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def generate_api_key() -> IssuedApiKey:
    """Generate a new vf_<public_id>.<secret> API key and its SHA-256 hash."""
    public_id = secrets.token_hex(PUBLIC_ID_NUM_BYTES)
    secret = secrets.token_urlsafe(SECRET_NUM_BYTES)
    full_key = f"{API_KEY_PREFIX}{public_id}.{secret}"
    key_hash = hash_api_secret(secret)
    return IssuedApiKey(
        public_id=public_id,
        secret=secret,
        full_key=full_key,
        key_hash=key_hash,
    )


def parse_api_key(presented_key: str) -> ParsedApiKey:
    """Strictly parse a presented vf_<public_id>.<secret> bearer API key."""
    if (
        not isinstance(presented_key, str)
        or not presented_key
        or presented_key != presented_key.strip()
        or not presented_key.startswith(API_KEY_PREFIX)
    ):
        raise AuthenticationError("Invalid API key")

    remainder = presented_key[len(API_KEY_PREFIX) :]
    if remainder.count(".") != 1:
        raise AuthenticationError("Invalid API key")

    public_id, secret = remainder.split(".", 1)
    if not _PUBLIC_ID_RE.fullmatch(public_id) or not _SECRET_RE.fullmatch(
        secret
    ):
        raise AuthenticationError("Invalid API key")

    return ParsedApiKey(public_id=public_id, secret=secret)


def verify_api_secret(presented_secret: str, stored_hash: str) -> bool:
    """Verify a presented API secret against a SHA-256 hex digest."""
    if not isinstance(stored_hash, str) or not _SHA256_HEX_RE.fullmatch(
        stored_hash
    ):
        raise ValueError(
            "Stored hash must be a 64-character lowercase hexadecimal string"
        )
    if not isinstance(presented_secret, str) or not presented_secret:
        return False

    candidate_hash = hash_api_secret(presented_secret)
    return hmac.compare_digest(candidate_hash, stored_hash)
