"""Database configuration and session management."""

import logging
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

logger = logging.getLogger(__name__)

def get_engine() -> AsyncEngine:
    """Create and return the async database engine."""
    url = settings.app_database_url
    if url.startswith("sqlite") or settings.db_pool_size <= 0:
        return create_async_engine(
            url,
            poolclass=NullPool,
            echo=False,
            pool_pre_ping=True,
        )
    return create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        echo=False,
    )

engine = get_engine()

# Async session factory
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

async def init_db() -> None:
    """Initialize database tables."""
    from app.models.document import Base as DocumentBase
    from app.models.question_paper import Base as QPBase
    from app.models.job import Base as JobBase
    from app.models.chunk import Base as ChunkBase
    from app.models.user import Base as UserBase
    from app.models.book import Base as BookBase
    from app.models.book_chapter import Base as BookChapterBase
    from app.models.exam import Base as ExamBase

    # Make the backend visible: a missing DATABASE_URL / POSTGRES_PASSWORD silently
    # falls back to a local SQLite file, which is wrong in a container deployment.
    if engine.url.get_backend_name() == "sqlite":
        logger.warning(
            "App database is SQLite (%s): neither DATABASE_URL nor POSTGRES_PASSWORD is set. "
            "Set them in the deployment environment to use PostgreSQL.",
            engine.url.database,
        )
    else:
        logger.info("App database: %s", engine.url.render_as_string(hide_password=True))

    # Since we have multiple Base classes (one per file in the current structure),
    # we need to create tables for each.
    async with engine.begin() as conn:
        await conn.run_sync(DocumentBase.metadata.create_all)
        await conn.run_sync(QPBase.metadata.create_all)
        await conn.run_sync(JobBase.metadata.create_all)
        await conn.run_sync(ChunkBase.metadata.create_all)
        await conn.run_sync(UserBase.metadata.create_all)
        await conn.run_sync(BookBase.metadata.create_all)
        await conn.run_sync(BookChapterBase.metadata.create_all)
        await conn.run_sync(ExamBase.metadata.create_all)

    from app.services.user_service import UserService
    async with async_session_factory() as session:
        await UserService().ensure_bootstrap_admin(session)

    logger.info("Database tables initialized successfully.")

async def close_db() -> None:
    """Close database connections."""
    await engine.dispose()

# Event listener for connection pool management
@event.listens_for(engine.sync_engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable foreign keys in SQLite (for dev/testing)."""
    assert connection_record is not None
