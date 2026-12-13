"""PostgreSQL access layer built on psycopg 3 async connection pool."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import settings

pool = AsyncConnectionPool(
    conninfo=settings.database_url,
    min_size=settings.db_pool_min_size,
    max_size=settings.db_pool_max_size,
    open=False,
    kwargs={"row_factory": dict_row},
)


async def open_pool() -> None:
    await pool.open(wait=True, timeout=30)


async def close_pool() -> None:
    await pool.close()


@asynccontextmanager
async def connection() -> AsyncIterator[Any]:
    """Acquire a pooled connection. Commits on success, rolls back on error."""
    async with pool.connection() as conn:
        yield conn


async def fetch_one(
    conn: Any, query: str, params: Sequence[Any] | None = None
) -> dict[str, Any] | None:
    async with conn.cursor() as cur:
        await cur.execute(query, params)
        return await cur.fetchone()


async def fetch_all(
    conn: Any, query: str, params: Sequence[Any] | None = None
) -> list[dict[str, Any]]:
    async with conn.cursor() as cur:
        await cur.execute(query, params)
        rows = await cur.fetchall()
        return list(rows)


async def fetch_val(
    conn: Any, query: str, params: Sequence[Any] | None = None
) -> Any:
    row = await fetch_one(conn, query, params)
    if row is None:
        return None
    return next(iter(row.values()))


async def execute(
    conn: Any, query: str, params: Sequence[Any] | None = None
) -> int:
    async with conn.cursor() as cur:
        await cur.execute(query, params)
        return cur.rowcount


async def call_procedure(
    conn: Any, name: str, params: Sequence[Any] | None = None
) -> None:
    placeholders = ", ".join(["%s"] * len(params or []))
    async with conn.cursor() as cur:
        await cur.execute(f"CALL {name}({placeholders})", params or [])


def paginate(limit: int, offset: int) -> str:
    """Safe LIMIT/OFFSET clause builder (values are validated ints)."""
    return f" LIMIT {int(limit)} OFFSET {int(offset)}"
