"""Async SQLAlchemy engine and session factory.

Uses asyncpg as the async driver for PostgreSQL + TimescaleDB.
Implements connection pooling with health checks and automatic reconnection.

All database operations use the AsyncSession dependency from app.core.dependencies.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy import MetaData, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)
settings = get_settings()


# ─── Engine Configuration ────────────────────────────────────────────────
def _is_postgres_url(url: str) -> bool:
    lower = url.lower()
    return lower.startswith("postgresql") or lower.startswith("postgres://")


def _get_engine_kwargs(db_url: str | None = None, *, app_name: str = "neuroquant-api") -> dict:
    target_url = db_url if db_url is not None else settings.DATABASE_URL
    kwargs: dict = {
        "echo": settings.DEBUG,
        "echo_pool": settings.DEBUG,
    }

    is_postgres = _is_postgres_url(target_url)

    if is_postgres:
        is_supabase_pooler = "pooler.supabase.com" in target_url or ":6543" in target_url
        use_null_pool = settings.DB_POOL_MODE == "transaction" or ":6543" in target_url

        server_settings: dict[str, str] = {"application_name": app_name}
        # Only pass Postgres GUC timeouts directly when not behind a transaction pooler
        # (PgBouncer/Supavisor transaction mode can reject non-standard startup params).
        if not use_null_pool and not is_supabase_pooler:
            stmt_ms = max(1000, int(getattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000)))
            server_settings["statement_timeout"] = str(stmt_ms)
            server_settings["lock_timeout"] = "5000"
            server_settings["idle_in_transaction_session_timeout"] = "30000"

        command_timeout = max(1.0, float(getattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000)) / 1000.0)
        connect_args: dict = {
            "server_settings": server_settings,
            "command_timeout": command_timeout,
            "timeout": 10.0,
        }
        if settings.DB_SSL_REQUIRED:
            # "require" (encrypt, don't verify the cert chain) rather than
            # True (full verification via ssl.create_default_context()):
            # Supabase's connection pooler (PgBouncer/Supavisor) presents a
            # certificate chain that terminates in a self-signed cert not
            # in the public CA trust store.
            connect_args["ssl"] = "require"

        if use_null_pool or is_supabase_pooler:
            connect_args["statement_cache_size"] = 0
            connect_args["prepared_statement_cache_size"] = 0

        if use_null_pool:
            kwargs["poolclass"] = NullPool
        else:
            kwargs["pool_size"] = getattr(settings, "DB_POOL_SIZE", 10)
            kwargs["max_overflow"] = getattr(settings, "DB_MAX_OVERFLOW", 10)
            kwargs["pool_timeout"] = getattr(settings, "DB_POOL_TIMEOUT", 10)
            kwargs["pool_pre_ping"] = True
            kwargs["pool_recycle"] = (
                min(getattr(settings, "DB_POOL_RECYCLE", 300), 300)
                if is_supabase_pooler
                else getattr(settings, "DB_POOL_RECYCLE", 1800)
            )

        kwargs["connect_args"] = connect_args

    return kwargs


def _normalize_async_db_url(url: str) -> str:
    """Ensure the URL uses an async driver (asyncpg for PostgreSQL, aiosqlite for SQLite)."""
    if not url:
        return url
    if url.startswith("postgresql+asyncpg://") or url.startswith("sqlite+aiosqlite://"):
        return url
    if url.startswith("postgresql+psycopg2://"):
        return url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    if url.startswith("sqlite://"):
        return url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    return url


engine = create_async_engine(
    # `create_async_engine` only builds the Engine object here; it does not
    # connect. If DATABASE_URL is unset (misconfigured deployment), fail
    # loudly the moment anything actually tries to use this engine, instead
    # of silently connecting to "postgres:postgres@localhost:5432" - the
    # single most common real local Postgres default, which risks silently
    # reading from/writing to an unrelated real database rather than
    # surfacing the missing configuration.
    _normalize_async_db_url(
        settings.DATABASE_URL
        or "postgresql+asyncpg://DATABASE_URL_NOT_CONFIGURED:@localhost/DATABASE_URL_NOT_CONFIGURED"
    ),
    **_get_engine_kwargs(),
)

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles


@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


logger.debug(
    "database_engine_created",
    database_url=settings.DATABASE_URL.split("@")[1] if "@" in settings.DATABASE_URL else "***",
    pool_size=settings.DB_POOL_SIZE,
    mode="production" if settings.is_production else "development",
)


# ─── Session Factory ──────────────────────────────────────────────────────
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)

# Optional read-replica engine for offloading read-heavy queries.
# Falls back transparently to the primary engine when READ_DATABASE_URL is unset.
_read_db_url = getattr(settings, "READ_DATABASE_URL", "").strip()
read_engine = (
    create_async_engine(
        _normalize_async_db_url(_read_db_url),
        **_get_engine_kwargs(_read_db_url, app_name="neuroquant-api-read"),
    )
    if _read_db_url
    else engine
)
read_session_factory = (
    async_sessionmaker(
        read_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )
    if _read_db_url
    else async_session_factory
)

logger.debug("database_session_factory_created", read_replica_enabled=bool(_read_db_url))


# ─── ORM Base Class ───────────────────────────────────────────────────────
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    """Base class for all SQLAlchemy ORM models.

    All model classes should inherit from this to be tracked
    by the ORM and included in migrations.

    Example:
        class User(Base):
            __tablename__ = "users"
            id: Mapped[str] = mapped_column(primary_key=True)
            email: Mapped[str] = mapped_column(unique=True)
    """

    pass


# ─── Session Dependency ────────────────────────────────────────────────
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Get an async database session for dependency injection.

    DEPRECATED: Use get_db() from app.core.dependencies instead.
    This function is kept for backwards compatibility.
    """
    from contextlib import suppress

    async with async_session_factory() as session:
        try:
            yield session
            if session.in_transaction():
                if (
                    session.new
                    or session.dirty
                    or session.deleted
                    or session.info.get("dirty_core_write")
                ):
                    await session.commit()
                else:
                    await session.rollback()
        except Exception:
            with suppress(Exception):
                await session.rollback()
            raise


async def get_read_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a read-only database session (uses READ_DATABASE_URL when configured)."""
    from contextlib import suppress

    async with read_session_factory() as session:
        try:
            yield session
        finally:
            if session.in_transaction():
                with suppress(Exception):
                    await session.rollback()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Compatibility alias for legacy imports expecting get_db."""
    async for session in get_session():
        yield session


# ─── Utility Functions ────────────────────────────────────────────────
async def create_all_for_tests() -> None:
    """Initialize database schema by creating all tables.

    Creates all tables defined in Base.metadata.
    Should be called during application startup for new databases.

    Args:
        None

    Returns:
        None

    Raises:
        Exception: If database operations fail.

    Example:
        # In main.py startup
        if settings.INIT_DB_ON_STARTUP:
            await init_db()
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("database_schema_initialized")


async def drop_db() -> None:
    """Drop all tables from the database.

    DANGEROUS: This deletes all data. Only use in development/testing.

    Args:
        None

    Returns:
        None

    Raises:
        Exception: If database operations fail.
    """
    if settings.is_production:
        raise RuntimeError("Cannot drop database in production")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    logger.warning("database_schema_dropped")


async def get_db_health() -> dict[str, bool]:
    """Check database connection health.

    Args:
        None

    Returns:
        dict: {"healthy": bool, "connection": bool, "tables": bool}

    Raises:
        None: Returns health status even if checks fail.
    """
    health = {"healthy": True, "connection": False, "tables": False}

    try:
        async with async_session_factory() as session:
            result = await session.execute(text("SELECT 1"))
            health["connection"] = bool(result.scalar())

            # Check if any tables exist
            result = await session.execute(
                text(
                    """
                    SELECT COUNT(*) FROM information_schema.tables
                    WHERE table_schema = 'public'
                    """
                )
            )
            table_count = result.scalar() or 0
            health["tables"] = table_count > 0
            health["healthy"] = all(health[k] for k in ["connection", "tables"])

    except Exception as e:
        logger.warning("database_health_check_error", error=str(e))
        health["healthy"] = False

    return health
