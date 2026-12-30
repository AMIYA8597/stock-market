"""Shared distributed locking helpers for safe multi-replica execution.

Provides:
- ``RedisDistributedLock``: atomic ``SET key token NX EX ttl`` acquisition,
  Lua compare-and-expire renewal, and Lua compare-and-delete release.
  Fails **closed** when ``REDIS_URL`` is configured but real Redis is down so
  two replicas never elect themselves leader during a network blip.
- ``distributed_lock()``: async context manager around ``RedisDistributedLock``.
- ``try_pg_advisory_xact_lock()``: transaction-scoped Postgres advisory lock
  (returns ``True`` on SQLite so local dev/tests keep working).
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.redis_client import InMemoryCache, get_redis_client

logger = get_logger(__name__)

_LUA_RELEASE = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
else
    return 0
end
"""

_LUA_RENEW = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("EXPIRE", KEYS[1], tonumber(ARGV[2]))
else
    return 0
end
"""


def make_instance_id() -> str:
    """Return a globally unique replica/process lock owner token."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"


class RedisDistributedLock:
    """Atomic Redis lease lock with safe ownership verification."""

    def __init__(
        self,
        key: str,
        ttl_seconds: int = 60,
        *,
        owner_id: str | None = None,
        redis_client: Any | None = None,
    ) -> None:
        self.key = key
        self.ttl_seconds = max(5, int(ttl_seconds))
        self.owner_id = owner_id or make_instance_id()
        self._explicit_redis = redis_client
        self._acquired = False
        self._redis: Any | None = None

    @property
    def acquired(self) -> bool:
        return self._acquired

    async def _client(self) -> Any:
        if self._explicit_redis is not None:
            return self._explicit_redis
        return await get_redis_client()

    async def acquire(self) -> bool:
        """Attempt to acquire the lock atomically. Fails closed on real-Redis outages."""
        settings = get_settings()
        redis_configured = bool((settings.REDIS_URL or "").strip())
        try:
            redis = await self._client()
            if isinstance(redis, InMemoryCache) and redis_configured and settings.is_production:
                # Never allow multiple production replicas to all become "leader"
                # inside their private InMemoryCache when Redis is down.
                logger.warning("distributed_lock_fail_closed_fallback key=%s", self.key)
                self._acquired = False
                return False

            ok = await redis.set(self.key, self.owner_id, ex=self.ttl_seconds, nx=True)
            self._redis = redis
            self._acquired = bool(ok)
            return self._acquired
        except Exception as exc:
            if redis_configured:
                logger.warning("distributed_lock_acquire_error key=%s error=%s", self.key, str(exc))
                self._acquired = False
                return False
            self._acquired = True
            return True

    async def renew(self, ttl_seconds: int | None = None) -> bool:
        """Atomically extend the lock TTL only if we still own it."""
        if not self._acquired:
            return False
        ttl = max(5, int(ttl_seconds if ttl_seconds is not None else self.ttl_seconds))
        try:
            redis = self._redis or await self._client()
            if isinstance(redis, InMemoryCache):
                current = await redis.get(self.key)
                if current == self.owner_id:
                    await redis.set(self.key, self.owner_id, ex=ttl)
                    return True
                self._acquired = False
                return False
            result = await redis.eval(_LUA_RENEW, 1, self.key, self.owner_id, str(ttl))
            still_owner = bool(result)
            if not still_owner:
                self._acquired = False
            return still_owner
        except Exception as exc:
            logger.warning("distributed_lock_renew_error key=%s error=%s", self.key, str(exc))
            self._acquired = False
            return False

    async def release(self) -> bool:
        """Atomically release the lock only if we still own it."""
        if not self._acquired:
            return False
        released = False
        try:
            redis = self._redis or await self._client()
            if isinstance(redis, InMemoryCache):
                current = await redis.get(self.key)
                if current == self.owner_id:
                    await redis.delete(self.key)
                    released = True
            else:
                result = await redis.eval(_LUA_RELEASE, 1, self.key, self.owner_id)
                released = bool(result)
        except Exception as exc:
            logger.warning("distributed_lock_release_error key=%s error=%s", self.key, str(exc))
        finally:
            self._acquired = False
        return released


@asynccontextmanager
async def distributed_lock(
    key: str,
    ttl_seconds: int = 60,
    *,
    redis_client: Any | None = None,
) -> AsyncIterator[bool]:
    """Yield ``True`` if lock was acquired, ``False`` otherwise; releases on exit."""
    lock = RedisDistributedLock(key, ttl_seconds=ttl_seconds, redis_client=redis_client)
    acquired = await lock.acquire()
    try:
        yield acquired
    finally:
        if acquired:
            await lock.release()


async def try_pg_advisory_xact_lock(session: Any, name: str) -> bool:
    """Acquire a transaction-scoped Postgres advisory lock by string name.

    Returns ``True`` immediately on non-Postgres dialects (e.g. SQLite in tests).
    Automatically released when the transaction commits or rolls back.
    """
    from sqlalchemy import text

    try:
        bind = session.get_bind() if hasattr(session, "get_bind") else None
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
        if dialect_name and dialect_name != "postgresql":
            return True
    except Exception:
        pass

    try:
        res = await session.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:lock_name))"),
            {"lock_name": name},
        )
        return bool(res.scalar())
    except Exception as exc:
        logger.warning("pg_advisory_xact_lock_failed_closed name=%s err=%s", name, str(exc))
        return False
