from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import text
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

engine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_size=10,
    max_overflow=20,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db():
    """Create all tables. Run once on startup."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, checkfirst=True)
        await conn.execute(text(
            "ALTER TABLE goals ADD COLUMN IF NOT EXISTS "
            "difficulty VARCHAR(6) NOT NULL DEFAULT 'MEDIUM'"
        ))
        await conn.execute(text(
            "ALTER TABLE daily_goal_logs ADD COLUMN IF NOT EXISTS "
            "skipped BOOLEAN NOT NULL DEFAULT FALSE"
        ))