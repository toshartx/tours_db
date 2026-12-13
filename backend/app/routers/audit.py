"""Audit log and login attempts (admin only, read-only)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ..db import connection, fetch_all, fetch_one, paginate
from ..schemas import AuditListOut, AuditRow, LoginAttemptListOut, LoginAttemptRow
from ..security import require_roles

router = APIRouter(tags=["Аудит"])


@router.get(
    "/audit",
    response_model=AuditListOut,
    summary="Журнал аудита (админ)",
    description="Таблица `audit_log` защищена от UPDATE/DELETE триггером и правами БД.",
)
async def list_audit(
    user_id: int | None = None,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: dict[str, Any] = Depends(require_roles("admin")),
) -> AuditListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if user_id is not None:
        where.append("a.user_id = %s")
        params.append(user_id)
    if action:
        where.append("a.action = %s")
        params.append(action)
    if entity_type:
        where.append("a.entity_type = %s")
        params.append(entity_type)
    if entity_id is not None:
        where.append("a.entity_id = %s")
        params.append(entity_id)
    if date_from:
        where.append("a.created_at >= %s::timestamptz")
        params.append(date_from)
    if date_to:
        where.append("a.created_at <= %s::timestamptz")
        params.append(date_to)
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(
            conn, f"SELECT COUNT(*) AS cnt FROM audit_log a{where_sql}", params
        )
        rows = await fetch_all(
            conn,
            f"""
            SELECT a.id, a.user_id, u.username, a.action, a.entity_type, a.entity_id,
                   a.old_values, a.new_values, a.ip_address::text, a.user_agent, a.created_at
            FROM audit_log a
            LEFT JOIN users u ON u.user_id = a.user_id
            {where_sql}
            ORDER BY a.created_at DESC, a.id DESC{paginate(limit, offset)}
            """,
            params,
        )
    return AuditListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[AuditRow(**row) for row in rows],
    )


@router.get(
    "/audit/actions",
    response_model=list[str],
    summary="Список типов действий в аудите (админ)",
)
async def audit_actions(
    _: dict[str, Any] = Depends(require_roles("admin")),
) -> list[str]:
    async with connection() as conn:
        rows = await fetch_all(
            conn, "SELECT DISTINCT action FROM audit_log ORDER BY action"
        )
    return [row["action"] for row in rows]


@router.get(
    "/login-attempts",
    response_model=LoginAttemptListOut,
    summary="Попытки входа (админ)",
    description="Таблица `login_attempts`; ретеншн 30–90 дней (см. docs/PROJECT.md).",
)
async def list_login_attempts(
    username: str | None = None,
    success: bool | None = None,
    failure_reason: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: dict[str, Any] = Depends(require_roles("admin")),
) -> LoginAttemptListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if username:
        where.append("la.username ILIKE %s")
        params.append(f"%{username}%")
    if success is not None:
        where.append("la.success = %s")
        params.append(success)
    if failure_reason:
        where.append("la.failure_reason = %s")
        params.append(failure_reason)
    if date_from:
        where.append("la.created_at >= %s::timestamptz")
        params.append(date_from)
    if date_to:
        where.append("la.created_at <= %s::timestamptz")
        params.append(date_to)
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(
            conn, f"SELECT COUNT(*) AS cnt FROM login_attempts la{where_sql}", params
        )
        rows = await fetch_all(
            conn,
            f"""
            SELECT la.id, la.user_id, la.username, la.success, la.failure_reason,
                   la.ip_address::text, la.user_agent, la.created_at
            FROM login_attempts la
            {where_sql}
            ORDER BY la.created_at DESC, la.id DESC{paginate(limit, offset)}
            """,
            params,
        )
    return LoginAttemptListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[LoginAttemptRow(**row) for row in rows],
    )
