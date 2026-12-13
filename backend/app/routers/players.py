"""Players: public cards, self-service profile, moderation (ban/unban)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from ..audit import write_audit
from ..db import call_procedure, connection, execute, fetch_all, fetch_one, paginate
from ..errors import ApiError
from ..helpers import get_user_row
from ..schemas import (
    BanIn,
    Message,
    PlayerDetailOut,
    PlayerListOut,
    PlayerOut,
    PlayerStats,
    PlayerTeamRef,
    PlayerUpdate,
)
from ..security import get_current_user, require_roles

router = APIRouter(prefix="/players", tags=["Игроки"])

PLAYER_COLUMNS = """
SELECT player_id, user_id, nickname, real_name, country, birth_date, is_banned, created_at
FROM players
"""


async def _player_row(conn: Any, player_id: int) -> dict[str, Any]:
    row = await fetch_one(conn, PLAYER_COLUMNS + " WHERE player_id = %s", (player_id,))
    if row is None:
        raise ApiError(404, "Игрок не найден", code="not_found")
    return row


async def _player_detail(conn: Any, player_id: int) -> dict[str, Any]:
    row = await _player_row(conn, player_id)
    history = await fetch_all(
        conn,
        """
        SELECT tm.team_id, t.name, t.tag, tm.role, tm.joined_at, tm.left_at
        FROM team_members tm
        JOIN teams t ON t.team_id = tm.team_id
        WHERE tm.player_id = %s
        ORDER BY tm.joined_at DESC, tm.left_at DESC NULLS FIRST
        """,
        (player_id,),
    )
    current = next((item for item in history if item["left_at"] is None), None)

    stats = await fetch_one(
        conn,
        """
        SELECT
            COUNT(*) AS matches_played,
            COUNT(*) FILTER (
                WHERE (m.team_a_id = tm.team_id AND m.score_a > m.score_b)
                   OR (m.team_b_id = tm.team_id AND m.score_b > m.score_a)
            ) AS wins,
            COUNT(*) FILTER (
                WHERE (m.team_a_id = tm.team_id AND m.score_a < m.score_b)
                   OR (m.team_b_id = tm.team_id AND m.score_b < m.score_a)
            ) AS losses
        FROM team_members tm
        JOIN matches m
          ON m.team_a_id = tm.team_id OR m.team_b_id = tm.team_id
        WHERE tm.player_id = %s AND m.status = 'finished'
        """,
        (player_id,),
    )
    return {
        **row,
        "current_team": PlayerTeamRef(**current) if current else None,
        "team_history": [PlayerTeamRef(**item) for item in history],
        "stats": PlayerStats(**stats) if stats else PlayerStats(),
    }


@router.get("", response_model=PlayerListOut, summary="Список игроков с поиском и фильтрами")
async def list_players(
    q: str | None = Query(default=None, description="Поиск по нику / настоящему имени"),
    country: str | None = Query(default=None, min_length=2, max_length=2),
    is_banned: bool | None = None,
    team_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PlayerListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if q:
        where.append("(p.nickname ILIKE %s OR p.real_name ILIKE %s)")
        params.extend([f"%{q}%", f"%{q}%"])
    if country:
        where.append("p.country = upper(%s)")
        params.append(country)
    if is_banned is not None:
        where.append("p.is_banned = %s")
        params.append(is_banned)
    if team_id is not None:
        where.append(
            "EXISTS (SELECT 1 FROM team_members tm WHERE tm.player_id = p.player_id "
            "AND tm.team_id = %s AND tm.left_at IS NULL)"
        )
        params.append(team_id)
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(conn, f"SELECT COUNT(*) AS cnt FROM players p{where_sql}", params)
        rows = await fetch_all(
            conn,
            f"""SELECT p.player_id, p.user_id, p.nickname, p.real_name, p.country,
                       p.birth_date, p.is_banned, p.created_at
                FROM players p{where_sql}
                ORDER BY p.nickname{paginate(limit, offset)}""",
            params,
        )
    return PlayerListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[PlayerOut(**row) for row in rows],
    )


@router.get(
    "/me",
    response_model=PlayerDetailOut,
    summary="Мой игровой профиль",
)
async def my_player(user: dict[str, Any] = Depends(get_current_user)) -> PlayerDetailOut:
    async with connection() as conn:
        row = await fetch_one(
            conn, "SELECT player_id FROM players WHERE user_id = %s", (user["user_id"],)
        )
        if row is None:
            raise ApiError(404, "У вас нет игрового профиля", code="player_profile_required")
        detail = await _player_detail(conn, row["player_id"])
    return PlayerDetailOut(**detail)


@router.get(
    "/{player_id}",
    response_model=PlayerDetailOut,
    summary="Карточка игрока: команда, история, статистика",
)
async def get_player(player_id: int) -> PlayerDetailOut:
    async with connection() as conn:
        detail = await _player_detail(conn, player_id)
    return PlayerDetailOut(**detail)


@router.patch(
    "/{player_id}",
    response_model=PlayerOut,
    summary="Редактирование профиля игрока (сам игрок или админ)",
)
async def update_player(
    player_id: int,
    payload: PlayerUpdate,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> PlayerOut:
    async with connection() as conn:
        old = await _player_row(conn, player_id)
        is_self = old["user_id"] == user["user_id"]
        if not is_self and "admin" not in user["roles"]:
            raise ApiError(403, "Можно редактировать только свой профиль", code="forbidden")

        sets: list[str] = []
        params: list[Any] = []
        if payload.nickname is not None:
            sets.append("nickname = %s")
            params.append(payload.nickname)
        if payload.real_name is not None:
            sets.append("real_name = %s")
            params.append(payload.real_name)
        if payload.country is not None:
            sets.append("country = upper(%s)")
            params.append(payload.country)
        if payload.birth_date is not None:
            sets.append("birth_date = %s")
            params.append(payload.birth_date)
        if not sets:
            return PlayerOut(**old)
        params.append(player_id)
        await execute(conn, f"UPDATE players SET {', '.join(sets)} WHERE player_id = %s", params)
        fresh = await _player_row(conn, player_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UPDATE",
            entity_type="player",
            entity_id=player_id,
            old_values=old,
            new_values=fresh,
            request=request,
        )
    return PlayerOut(**fresh)


@router.post(
    "/{player_id}/ban",
    response_model=Message,
    summary="Забанить игрока (судья / админ)",
    description="Вызывает процедуру `sp_ban_player`: ставит `is_banned`, закрывает "
    "связанные тикеты и пишет запись в `audit_log`.",
)
async def ban_player(
    player_id: int,
    payload: BanIn,
    request: Request,
    judge: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> Message:
    async with connection() as conn:
        old = await _player_row(conn, player_id)
        if old["is_banned"]:
            raise ApiError(409, "Игрок уже забанен", code="already_banned")
        await call_procedure(conn, "sp_ban_player", (player_id, payload.reason))
        await write_audit(
            conn,
            user_id=judge["user_id"],
            action="BAN_PLAYER",
            entity_type="player",
            entity_id=player_id,
            old_values={"is_banned": old["is_banned"]},
            new_values={"is_banned": True, "reason": payload.reason},
            request=request,
        )
    return Message(message="Игрок забанен")


@router.post(
    "/{player_id}/unban",
    response_model=Message,
    summary="Разбанить игрока (судья / админ)",
)
async def unban_player(
    player_id: int,
    request: Request,
    judge: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> Message:
    async with connection() as conn:
        old = await _player_row(conn, player_id)
        if not old["is_banned"]:
            raise ApiError(409, "Игрок не забанен", code="not_banned")
        await execute(conn, "UPDATE players SET is_banned = FALSE WHERE player_id = %s", (player_id,))
        await write_audit(
            conn,
            user_id=judge["user_id"],
            action="UNBAN_PLAYER",
            entity_type="player",
            entity_id=player_id,
            old_values={"is_banned": True},
            new_values={"is_banned": False},
            request=request,
        )
    return Message(message="Игрок разбанен")
