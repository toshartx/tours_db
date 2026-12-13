"""Tickets (complaints) processed by judges."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status

from ..audit import write_audit
from ..db import call_procedure, connection, execute, fetch_all, fetch_one, paginate
from ..errors import ApiError
from ..schemas import (
    Message,
    TicketAssignIn,
    TicketCreate,
    TicketListOut,
    TicketOut,
    TicketRejectIn,
    TicketResolveIn,
    TicketUpdate,
)
from ..security import get_current_user, require_roles

router = APIRouter(prefix="/tickets", tags=["Тикеты"])

TICKET_SELECT = """
SELECT tk.ticket_id, tk.author_id, au.username AS author_username,
       tk.subject, tk.body, tk.category, tk.status, tk.priority,
       tk.entity_type, tk.entity_id, tk.assigned_to,
       ju.username AS assigned_username,
       tk.resolved_at, tk.created_at
FROM tickets tk
LEFT JOIN users au ON au.user_id = tk.author_id
LEFT JOIN users ju ON ju.user_id = tk.assigned_to
"""


async def _ticket_row(conn: Any, ticket_id: int) -> dict[str, Any]:
    row = await fetch_one(conn, TICKET_SELECT + " WHERE tk.ticket_id = %s", (ticket_id,))
    if row is None:
        raise ApiError(404, "Тикет не найден", code="not_found")
    return row


async def _ensure_judge_role(conn: Any, user_id: int) -> None:
    row = await fetch_one(
        conn,
        """
        SELECT 1 AS x FROM user_roles ur
        JOIN roles r ON r.role_id = ur.role_id
        WHERE ur.user_id = %s AND r.code IN ('judge', 'admin')
        """,
        (user_id,),
    )
    if row is None:
        raise ApiError(422, "Пользователь не является судьёй", code="not_judge")


@router.post(
    "",
    response_model=TicketOut,
    status_code=status.HTTP_201_CREATED,
    summary="Подать тикет / жалобу (игрок)",
    description="Вызывает `sp_create_ticket`. `entity_type` и `entity_id` передаются парой.",
)
async def create_ticket(
    payload: TicketCreate,
    request: Request,
    user: dict[str, Any] = Depends(
        require_roles("player", "captain", "judge", "organizer", "admin")
    ),
) -> TicketOut:
    if (payload.entity_type is None) != (payload.entity_id is None):
        raise ApiError(
            422,
            "entity_type и entity_id должны быть указаны вместе",
            code="invalid_entity",
        )
    async with connection() as conn:
        await call_procedure(
            conn,
            "sp_create_ticket",
            (
                user["user_id"],
                payload.subject,
                payload.body,
                payload.category,
                payload.entity_type,
                payload.entity_id,
                payload.priority,
            ),
        )
        row = await fetch_one(
            conn,
            "SELECT ticket_id FROM tickets WHERE author_id = %s ORDER BY ticket_id DESC LIMIT 1",
            (user["user_id"],),
        )
        assert row is not None
        ticket = await _ticket_row(conn, row["ticket_id"])
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CREATE_TICKET",
            entity_type="ticket",
            entity_id=ticket["ticket_id"],
            new_values={
                "subject": payload.subject,
                "category": payload.category,
                "entity_type": payload.entity_type,
                "entity_id": payload.entity_id,
            },
            request=request,
        )
    return TicketOut(**ticket)


@router.get(
    "",
    response_model=TicketListOut,
    summary="Список тикетов (судья / админ)",
)
async def list_tickets(
    status_filter: str | None = Query(
        default=None, alias="status", pattern="^(open|in_progress|resolved|rejected)$"
    ),
    category: str | None = Query(default=None, pattern="^(cheating|conduct|bug|other)$"),
    priority: str | None = Query(default=None, pattern="^(low|normal|high)$"),
    assigned_to: int | None = None,
    entity_type: str | None = Query(default=None, pattern="^(player|team|match|tournament)$"),
    entity_id: int | None = None,
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> TicketListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if status_filter:
        where.append("tk.status = %s")
        params.append(status_filter)
    if category:
        where.append("tk.category = %s")
        params.append(category)
    if priority:
        where.append("tk.priority = %s")
        params.append(priority)
    if assigned_to is not None:
        where.append("tk.assigned_to = %s")
        params.append(assigned_to)
    if entity_type:
        where.append("tk.entity_type = %s")
        params.append(entity_type)
    if entity_id is not None:
        where.append("tk.entity_id = %s")
        params.append(entity_id)
    if q:
        where.append("(tk.subject ILIKE %s OR tk.body ILIKE %s)")
        params.extend([f"%{q}%", f"%{q}%"])
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(
            conn, f"SELECT COUNT(*) AS cnt FROM tickets tk{where_sql}", params
        )
        rows = await fetch_all(
            conn,
            TICKET_SELECT
            + where_sql
            + " ORDER BY tk.created_at DESC"
            + paginate(limit, offset),
            params,
        )
    return TicketListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[TicketOut(**row) for row in rows],
    )


@router.get(
    "/me",
    response_model=TicketListOut,
    summary="Мои тикеты",
)
async def my_tickets(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict[str, Any] = Depends(get_current_user),
) -> TicketListOut:
    async with connection() as conn:
        params: list[Any] = [user["user_id"]]
        total = await fetch_one(
            conn, "SELECT COUNT(*) AS cnt FROM tickets tk WHERE tk.author_id = %s", params
        )
        rows = await fetch_all(
            conn,
            TICKET_SELECT
            + " WHERE tk.author_id = %s ORDER BY tk.created_at DESC"
            + paginate(limit, offset),
            params,
        )
    return TicketListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[TicketOut(**row) for row in rows],
    )


@router.get(
    "/{ticket_id}",
    response_model=TicketOut,
    summary="Тикет: судья/админ или автор",
)
async def get_ticket(
    ticket_id: int,
    user: dict[str, Any] = Depends(get_current_user),
) -> TicketOut:
    async with connection() as conn:
        ticket = await _ticket_row(conn, ticket_id)
    is_staff = bool({"judge", "admin"}.intersection(user["roles"]))
    if not is_staff and ticket["author_id"] != user["user_id"]:
        raise ApiError(403, "Нет доступа к тикету", code="forbidden")
    return TicketOut(**ticket)


@router.post(
    "/{ticket_id}/assign",
    response_model=Message,
    summary="Назначить тикет судье (судья / админ)",
    description="Вызывает `sp_assign_ticket`; по умолчанию назначает на текущего судью.",
)
async def assign_ticket(
    ticket_id: int,
    payload: TicketAssignIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> Message:
    judge_id = payload.judge_id or user["user_id"]
    async with connection() as conn:
        await _ticket_row(conn, ticket_id)
        await call_procedure(conn, "sp_assign_ticket", (ticket_id, judge_id))
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="ASSIGN_TICKET",
            entity_type="ticket",
            entity_id=ticket_id,
            new_values={"assigned_to": judge_id},
            request=request,
        )
    return Message(message="Тикет назначен")


@router.patch(
    "/{ticket_id}",
    response_model=TicketOut,
    summary="Изменить статус / приоритет / исполнителя (судья / админ)",
)
async def update_ticket(
    ticket_id: int,
    payload: TicketUpdate,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> TicketOut:
    async with connection() as conn:
        old = await _ticket_row(conn, ticket_id)
        sets: list[str] = []
        params: list[Any] = []
        if payload.status is not None:
            sets.append("status = %s")
            params.append(payload.status)
        if payload.priority is not None:
            sets.append("priority = %s")
            params.append(payload.priority)
        if payload.assigned_to is not None:
            await _ensure_judge_role(conn, payload.assigned_to)
            sets.append("assigned_to = %s")
            params.append(payload.assigned_to)
        if not sets:
            return TicketOut(**old)
        params.append(ticket_id)
        await execute(conn, f"UPDATE tickets SET {', '.join(sets)} WHERE ticket_id = %s", params)
        fresh = await _ticket_row(conn, ticket_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UPDATE_TICKET",
            entity_type="ticket",
            entity_id=ticket_id,
            old_values={
                "status": old["status"],
                "priority": old["priority"],
                "assigned_to": old["assigned_to"],
            },
            new_values={
                "status": fresh["status"],
                "priority": fresh["priority"],
                "assigned_to": fresh["assigned_to"],
            },
            request=request,
        )
    return TicketOut(**fresh)


@router.post(
    "/{ticket_id}/resolve",
    response_model=TicketOut,
    summary="Закрыть тикет: open/in_progress → resolved (судья / админ)",
    description="При `ban_player=true` и `entity_type='player'` вызывает `sp_ban_player`.",
)
async def resolve_ticket(
    ticket_id: int,
    payload: TicketResolveIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> TicketOut:
    async with connection() as conn:
        old = await _ticket_row(conn, ticket_id)
        if old["status"] in ("resolved", "rejected"):
            raise ApiError(409, "Тикет уже закрыт", code="already_closed")
        if payload.ban_player:
            if old["entity_type"] != "player" or old["entity_id"] is None:
                raise ApiError(
                    422,
                    "Забанить можно только игрока, привязанного к тикету",
                    code="invalid_entity",
                )
            await call_procedure(
                conn,
                "sp_ban_player",
                (old["entity_id"], payload.resolution or f"ticket #{ticket_id}"),
            )
        await execute(
            conn,
            "UPDATE tickets SET status = 'resolved' WHERE ticket_id = %s",
            (ticket_id,),
        )
        fresh = await _ticket_row(conn, ticket_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="RESOLVE_TICKET",
            entity_type="ticket",
            entity_id=ticket_id,
            old_values={"status": old["status"]},
            new_values={
                "status": "resolved",
                "resolution": payload.resolution,
                "banned_player": payload.ban_player,
            },
            request=request,
        )
    return TicketOut(**fresh)


@router.post(
    "/{ticket_id}/reject",
    response_model=TicketOut,
    summary="Отклонить тикет (судья / админ)",
)
async def reject_ticket(
    ticket_id: int,
    payload: TicketRejectIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> TicketOut:
    async with connection() as conn:
        old = await _ticket_row(conn, ticket_id)
        if old["status"] in ("resolved", "rejected"):
            raise ApiError(409, "Тикет уже закрыт", code="already_closed")
        await execute(
            conn,
            "UPDATE tickets SET status = 'rejected' WHERE ticket_id = %s",
            (ticket_id,),
        )
        fresh = await _ticket_row(conn, ticket_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="REJECT_TICKET",
            entity_type="ticket",
            entity_id=ticket_id,
            old_values={"status": old["status"]},
            new_values={"status": "rejected", "reason": payload.reason},
            request=request,
        )
    return TicketOut(**fresh)
