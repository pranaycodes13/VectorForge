import uuid
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AuthenticatedTenant:
    """Verified tenant identity resolved from a valid API key."""

    tenant_id: uuid.UUID
    tenant_name: str
    api_key_id: uuid.UUID
