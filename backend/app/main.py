import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.router import api_router
from app.core.database import engine
from app.services import embedder

logger = logging.getLogger(__name__)

_STARTUP_MIGRATION_ATTEMPTS = 5
_STARTUP_MIGRATION_BASE_DELAY_SECONDS = 2.0

# Mirrors input_embedding in data-pipeline/db/schema.sql for volumes created
# before the table existed.
_INPUT_EMBEDDING_DDL = (
    """
    CREATE TABLE IF NOT EXISTS input_embedding (
        embedding_id     BIGSERIAL PRIMARY KEY,
        user_id          UUID NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
        trip_id          UUID REFERENCES trip(trip_id) ON DELETE CASCADE,
        input_kind       TEXT NOT NULL,
        source_id        TEXT NOT NULL,
        embedder_version TEXT NOT NULL,
        vector           REAL[] NOT NULL,
        created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS input_embedding_trip_kind_idx ON input_embedding (trip_id, input_kind)",
    "CREATE INDEX IF NOT EXISTS input_embedding_user_idx ON input_embedding (user_id)",
)

# Mirror preference_submission and packing_item in data-pipeline/db/schema.sql
# for volumes created before those tables existed.
_APP_TABLES_DDL = (
    """
    CREATE TABLE IF NOT EXISTS preference_submission (
        trip_id      UUID NOT NULL,
        user_id      UUID NOT NULL,
        submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (trip_id, user_id),
        FOREIGN KEY (trip_id, user_id) REFERENCES membership(trip_id, user_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS packing_item (
        item_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        trip_id     UUID NOT NULL REFERENCES trip(trip_id) ON DELETE CASCADE,
        label       TEXT NOT NULL,
        packed      BOOLEAN NOT NULL DEFAULT FALSE,
        assignee_id UUID REFERENCES app_user(user_id) ON DELETE SET NULL,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS packing_item_trip_idx ON packing_item (trip_id)",
    # Street shapes of the current itinerary's legs, so the map never needs the
    # routing service again after the first time (restarts, new logins).
    """
    CREATE TABLE IF NOT EXISTS itinerary_route (
        trip_id     UUID PRIMARY KEY REFERENCES trip(trip_id) ON DELETE CASCADE,
        legs        JSONB NOT NULL,
        computed_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
)


async def _apply_startup_migrations() -> None:
    """Run additive schema fixes.

    Retries with backoff: the database can accept TCP connections (passing the
    compose healthcheck) a moment before it stops rejecting queries during
    Postgres startup recovery, which would otherwise crash the application.
    """
    for attempt in range(1, _STARTUP_MIGRATION_ATTEMPTS + 1):
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT ''")
                )
                await connection.execute(
                    text("ALTER TABLE trip ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT ''")
                )
                await connection.execute(
                    text("ALTER TABLE trip ADD COLUMN IF NOT EXISTS home_base_label TEXT NOT NULL DEFAULT ''")
                )
                await connection.execute(
                    text("ALTER TABLE itinerary_stop ADD COLUMN IF NOT EXISTS travel_min_from_prev SMALLINT")
                )
                await connection.execute(text("ALTER TABLE trip ADD COLUMN IF NOT EXISTS itinerary_solver TEXT"))
                await connection.execute(
                    text("ALTER TABLE trip ADD COLUMN IF NOT EXISTS itinerary_generated_at TIMESTAMPTZ")
                )
                await connection.execute(
                    text("ALTER TABLE itinerary_stop ADD COLUMN IF NOT EXISTS travel_mode_from_prev TEXT")
                )
                await connection.execute(
                    text(
                        "ALTER TABLE task ADD COLUMN IF NOT EXISTS assignee_id UUID "
                        "REFERENCES app_user(user_id) ON DELETE SET NULL"
                    )
                )
                # Trips created before invite links existed get a token now.
                missing_tokens = (
                    await connection.execute(text("SELECT trip_id FROM trip WHERE invite_token IS NULL"))
                ).all()
                for (trip_id,) in missing_tokens:
                    await connection.execute(
                        text("UPDATE trip SET invite_token = :token WHERE trip_id = :trip_id"),
                        {"token": secrets.token_urlsafe(18), "trip_id": trip_id},
                    )
                for statement in (*_INPUT_EMBEDDING_DDL, *_APP_TABLES_DDL):
                    await connection.execute(text(statement))
            return
        except DBAPIError:
            if attempt == _STARTUP_MIGRATION_ATTEMPTS:
                raise
            await asyncio.sleep(_STARTUP_MIGRATION_BASE_DELAY_SECONDS * attempt)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await _apply_startup_migrations()
    try:
        await asyncio.to_thread(embedder.warm_up)
    except Exception:
        # Requests still succeed without embeddings; each one retries the load.
        logger.exception("Embedding model failed to load")
    yield
    await engine.dispose()


app = FastAPI(title="Zoba Backend API", version="1.0.0", lifespan=lifespan)
app.include_router(api_router)


@app.get("/healthz", tags=["health"])
async def health_check() -> dict[str, str]:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    return {"status": "ok"}
