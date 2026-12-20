import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.core.exceptions import CollectionValidationError, StorageError
from app.services.rate_limit_service import (
    ROUTE_CATEGORIES,
    resolve_redis_key_prefix,
)


@dataclass(frozen=True, slots=True)
class CategoryUsage:
    """Aggregate request counts for a single bounded endpoint category."""

    attempted: int = 0
    permitted: int = 0
    rejected: int = 0


@dataclass(frozen=True, slots=True)
class UsageSummary:
    """Daily usage report for a single tenant or API key."""

    scope: str
    subject_id: uuid.UUID
    day: date
    attempted: int
    permitted: int
    rejected: int
    by_category: Mapping[str, CategoryUsage]


class UsageService:
    """Internal service retrieving privacy-safe daily usage totals from Redis."""

    def __init__(
        self,
        redis_client: aioredis.Redis,
        *,
        key_prefix: str | None = None,
    ) -> None:
        self._redis = redis_client
        self._key_prefix = resolve_redis_key_prefix(key_prefix)

    @property
    def key_prefix(self) -> str:
        return self._key_prefix

    @staticmethod
    def _resolve_day(day: date | None) -> date:
        if day is None:
            return datetime.now(UTC).date()
        if isinstance(day, datetime):
            return day.astimezone(UTC).date()
        if not isinstance(day, date):
            raise CollectionValidationError("day must be a valid date")
        return day

    @staticmethod
    def _build_summary(
        *,
        scope: str,
        subject_id: uuid.UUID,
        target_day: date,
        raw_hash: Mapping[str, str],
    ) -> UsageSummary:
        categories = {}
        for cat in sorted(ROUTE_CATEGORIES):
            categories[cat] = CategoryUsage(
                attempted=int(raw_hash.get(f"cat:{cat}:attempted", 0)),
                permitted=int(raw_hash.get(f"cat:{cat}:permitted", 0)),
                rejected=int(raw_hash.get(f"cat:{cat}:rejected", 0)),
            )
        return UsageSummary(
            scope=scope,
            subject_id=subject_id,
            day=target_day,
            attempted=int(raw_hash.get("attempted", 0)),
            permitted=int(raw_hash.get("permitted", 0)),
            rejected=int(raw_hash.get("rejected", 0)),
            by_category=MappingProxyType(categories),
        )

    async def get_tenant_usage(
        self,
        tenant_id: uuid.UUID,
        *,
        day: date | None = None,
    ) -> UsageSummary:
        """Retrieve daily aggregate usage totals for a verified tenant."""
        if not isinstance(tenant_id, uuid.UUID):
            raise CollectionValidationError("tenant_id must be a valid UUID")
        target_day = self._resolve_day(day)
        redis_key = (
            f"{self._key_prefix}:usage:tenant:{tenant_id}:"
            f"{target_day.strftime('%Y-%m-%d')}"
        )
        try:
            raw = await self._redis.hgetall(redis_key)
        except (RedisError, OSError) as exc:
            raise StorageError("Failed to retrieve tenant usage") from exc

        return self._build_summary(
            scope="tenant",
            subject_id=tenant_id,
            target_day=target_day,
            raw_hash=raw,
        )

    async def get_api_key_usage(
        self,
        api_key_id: uuid.UUID,
        *,
        day: date | None = None,
    ) -> UsageSummary:
        """Retrieve daily aggregate usage totals for a specific API key."""
        if not isinstance(api_key_id, uuid.UUID):
            raise CollectionValidationError("api_key_id must be a valid UUID")
        target_day = self._resolve_day(day)
        redis_key = (
            f"{self._key_prefix}:usage:key:{api_key_id}:"
            f"{target_day.strftime('%Y-%m-%d')}"
        )
        try:
            raw = await self._redis.hgetall(redis_key)
        except (RedisError, OSError) as exc:
            raise StorageError("Failed to retrieve API key usage") from exc

        return self._build_summary(
            scope="api_key",
            subject_id=api_key_id,
            target_day=target_day,
            raw_hash=raw,
        )
