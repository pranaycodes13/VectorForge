
class VectorForgeError(Exception):
    """Base exception for VectorForge."""


class VectorValidationError(VectorForgeError):
    """Raised when vector data is invalid."""


class DimensionMismatchError(VectorForgeError):
    """Raised when vector dimensions do not match."""


class UnsupportedMetricError(VectorForgeError):
    """Raised when a distance metric is unsupported."""


class DuplicateVectorError(VectorForgeError):
    """Raised when attempting to insert a duplicate vector ID."""


class VectorNotFoundError(VectorForgeError):
    """Raised when a requested vector ID does not exist."""


class CollectionNotFoundError(VectorForgeError):
    """Raised when a requested collection does not exist."""


class DuplicateCollectionError(VectorForgeError):
    """Raised when attempting to create a duplicate collection."""


class CollectionValidationError(VectorForgeError):
    """Raised when collection metadata or configuration is invalid."""


class StorageError(VectorForgeError):
    """Raised when a persistence or database error occurs."""


class AuthenticationError(VectorForgeError):
    """Raised when API authentication fails."""


class AuthorizationError(VectorForgeError):
    """Raised when an authenticated tenant lacks authorization."""


class RateLimitExceededError(VectorForgeError):
    """Raised when a tenant or API-key rate limit is exceeded."""

    def __init__(
        self,
        *,
        retry_after: int,
        limit: int,
        remaining: int,
        reset: int,
    ) -> None:
        super().__init__("Rate limit exceeded")
        self.retry_after = retry_after
        self.limit = limit
        self.remaining = remaining
        self.reset = reset


class RateLimiterUnavailableError(VectorForgeError):
    """Raised when the Redis rate-limiting backend is unavailable."""
