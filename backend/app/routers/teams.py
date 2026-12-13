"""Teams, rosters and membership applications."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response, status

from ..audit import write_audit
from ..db import call_procedure, connection, execute, fetch_all, fetch_one, paginate
from ..errors import ApiError
from ..helpers import (
    get_team_row,
    require_player_profile,
)
from ..schemas import (
    ApplicationIn,
    ApplicationListOut,
    ApplicationOut,
    MemberRoleUpdate,
    Message,
    TeamCreate,
    TeamDetailOut,
    TeamListOut,
    TeamMemberOut,
    TeamOut,
    TeamTournamentRef,
    TeamUpdate,
)
from ..security import ensure_team_captain_or_admin, get_current_user

router = APIRouter(tags=["Команды"])

ACTIVE_MEMBER_SQL = """
SELECT tm.player_id, p.user_id, p.nickname, p.real_name, p.country, p.is_banned,
       tm.role, tm.joined_at, tm.left_at
FROM team_members tm
JOIN players p ON p.player_id = tm.player_id
WHERE tm.team_id = %s
"""


async def _team_detail(conn: Any, team_id: int) -> dict[str, Any]:
    team = await get_team_row(conn, team_id)
    members = await fetch_all(
        conn,
        ACTIVE_MEMBER_SQL + " AND tm.left_at IS NULL ORDER BY tm.role, p.nickname",
        (team_id,),
    )
    tournaments = await fetch_all(
        conn,
        """
        SELECT tp.tournament_id, t.name, t.status, tp.seed
        FROM tournament_participants tp
        JOIN tournaments t ON t.tournament_id = tp.tournament_id
        WHERE tp.team_id = %s
        ORDER BY tp.registered_at DESC
        """,
        (team_id,),
    )
    return {
        **team,
        "members": [TeamMemberOut(**row) for row in members],
        "tournaments": [TeamTournamentRef(**row) for row in tournaments],
    }


async def _application_row(conn: Any, application_id: int) -> dict[str, Any]:
    row = await fetch_one(
        conn,
        """
        SELECT a.application_id, a.team_id, t.name AS team_name, a.player_id,
               p.nickname, a.message, a.status, a.reviewed_by, a.reviewed_at, a.created_at
        FROM applications a
        JOIN teams t ON t.team_id = a.team_id
        JOIN players p ON p.player_id = a.player_id
        WHERE a.application_id = %s
        """,
        (application_id,),
    )
    if row is None:
        raise ApiError(404, "Заявка не найдена", code="not_found")
    return row


@router.get(
    "/teams",
    response_model=TeamListOut,
    summary="Список команд (поиск по названию и тегу)",
    tags=["Команды"],
)
async def list_teams(
    q: str | None = Query(default=None, description="Поиск по name / tag"),
    include_disbanded: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> TeamListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if not include_disbanded:
        where.append("t.disbanded_at IS NULL")
    if q:
        where.append("(t.name ILIKE %s OR t.tag ILIKE %s)")
        params.extend([f"%{q}%", f"%{q}%"])
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(conn, f"SELECT COUNT(*) AS cnt FROM teams t{where_sql}", params)
        rows = await fetch_all(
            conn,
            f"""
            SELECT t.*,
                   (SELECT COUNT(*) FROM team_members tm
                    WHERE tm.team_id = t.team_id AND tm.left_at IS NULL) AS members_count
            FROM teams t{where_sql}
            ORDER BY t.name{paginate(limit, offset)}
            """,
            params,
        )
    return TeamListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[TeamOut(**row) for row in rows],
    )


@router.post(
    "/teams",
    response_model=TeamDetailOut,
    status_code=status.HTTP_201_CREATED,
    summary="Создать команду (игрок становится капитаном)",
    description="Вызывает `sp_create_team`: создаёт команду, добавляет создателя "
    "капитаном и выдаёт роль `captain`.",
)
async def create_team(
    payload: TeamCreate,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> TeamDetailOut:
    async with connection() as conn:
        await require_player_profile(conn, user)
        await call_procedure(
            conn, "sp_create_team", (user["user_id"], payload.name, payload.tag)
        )
        team = await fetch_one(
            conn,
            "SELECT team_id FROM teams WHERE name = %s",
            (payload.name,),
        )
        assert team is not None
        detail = await _team_detail(conn, team["team_id"])
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CREATE",
            entity_type="team",
            entity_id=team["team_id"],
            new_values={"name": payload.name, "tag": payload.tag},
            request=request,
        )
    return TeamDetailOut(**detail)


@router.get(
    "/teams/{team_id}",
    response_model=TeamDetailOut,
    summary="Карточка команды: состав, история, турниры",
)
async def get_team(team_id: int) -> TeamDetailOut:
    async with connection() as conn:
        detail = await _team_detail(conn, team_id)
    return TeamDetailOut(**detail)


@router.patch(
    "/teams/{team_id}",
    response_model=TeamOut,
    summary="Редактировать команду (капитан / админ)",
)
async def update_team(
    team_id: int,
    payload: TeamUpdate,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> TeamOut:
    async with connection() as conn:
        old = await get_team_row(conn, team_id)
        await ensure_team_captain_or_admin(conn, team_id, user)

        sets: list[str] = []
        params: list[Any] = []
        for field, value in (
            ("name", payload.name),
            ("tag", payload.tag),
            ("logo_url", payload.logo_url),
        ):
            if value is not None:
                sets.append(f"{field} = %s")
                params.append(value)
        if not sets:
            return TeamOut(**old)
        params.append(team_id)
        await execute(conn, f"UPDATE teams SET {', '.join(sets)} WHERE team_id = %s", params)
        fresh = await get_team_row(conn, team_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UPDATE",
            entity_type="team",
            entity_id=team_id,
            old_values=old,
            new_values=fresh,
            request=request,
        )
    return TeamOut(**fresh)


@router.delete(
    "/teams/{team_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Распустить команду (капитан / админ)",
    description="Проставляет `disbanded_at`; триггер `trg_teams_disband` завершает "
    "активные членства.",
)
async def disband_team(
    team_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Response:
    async with connection() as conn:
        old = await get_team_row(conn, team_id)
        await ensure_team_captain_or_admin(conn, team_id, user)
        if old["disbanded_at"] is not None:
            raise ApiError(409, "Команда уже расформирована", code="already_disbanded")
        await execute(conn, "UPDATE teams SET disbanded_at = now() WHERE team_id = %s", (team_id,))
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="DISBAND",
            entity_type="team",
            entity_id=team_id,
            old_values={"disbanded_at": None},
            new_values={"disbanded_at": "now()"},
            request=request,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/teams/{team_id}/members",
    response_model=list[TeamMemberOut],
    summary="Состав команды",
)
async def team_members(
    team_id: int,
    include_history: bool = Query(default=False, description="Включить бывших участников"),
) -> list[TeamMemberOut]:
    async with connection() as conn:
        await get_team_row(conn, team_id)
        sql = ACTIVE_MEMBER_SQL
        if not include_history:
            sql += " AND tm.left_at IS NULL"
        sql += " ORDER BY tm.left_at NULLS FIRST, tm.role, p.nickname"
        rows = await fetch_all(conn, sql, (team_id,))
    return [TeamMemberOut(**row) for row in rows]


@router.post(
    "/teams/{team_id}/leave",
    response_model=Message,
    summary="Выйти из команды (игрок)",
)
async def leave_team(
    team_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        player = await require_player_profile(conn, user)
        await get_team_row(conn, team_id)
        await call_procedure(conn, "sp_leave_team", (team_id, player["player_id"]))
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="LEAVE_TEAM",
            entity_type="team",
            entity_id=team_id,
            new_values={"player_id": player["player_id"]},
            request=request,
        )
    return Message(message="Вы покинули команду")


@router.delete(
    "/teams/{team_id}/members/{player_id}",
    response_model=Message,
    summary="Удалить игрока из состава (капитан / админ)",
)
async def remove_member(
    team_id: int,
    player_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        await get_team_row(conn, team_id)
        own = await fetch_one(
            conn, "SELECT player_id FROM players WHERE user_id = %s", (user["user_id"],)
        )
        is_self = own is not None and own["player_id"] == player_id
        is_super = "admin" in user["roles"] or "organizer" in user["roles"]
        if is_self:
            await call_procedure(conn, "sp_leave_team", (team_id, player_id))
        elif is_super:
            result = await fetch_one(
                conn,
                "SELECT 1 AS x FROM team_members "
                "WHERE team_id = %s AND player_id = %s AND left_at IS NULL",
                (team_id, player_id),
            )
            if result is None:
                raise ApiError(404, "Игрок не в активном составе", code="not_found")
            await execute(
                conn,
                "UPDATE team_members SET left_at = CURRENT_DATE "
                "WHERE team_id = %s AND player_id = %s AND left_at IS NULL",
                (team_id, player_id),
            )
        else:
            await ensure_team_captain_or_admin(conn, team_id, user)
            await call_procedure(
                conn, "sp_kick_player", (team_id, player_id, user["user_id"])
            )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="REMOVE_MEMBER",
            entity_type="team",
            entity_id=team_id,
            old_values={"player_id": player_id},
            request=request,
        )
    return Message(message="Игрок удалён из состава")


@router.patch(
    "/teams/{team_id}/members/{player_id}",
    response_model=Message,
    summary="Изменить роль в составе (капитан / админ)",
)
async def update_member_role(
    team_id: int,
    player_id: int,
    payload: MemberRoleUpdate,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        await get_team_row(conn, team_id)
        await ensure_team_captain_or_admin(conn, team_id, user)
        old = await fetch_one(
            conn,
            "SELECT role FROM team_members WHERE team_id = %s AND player_id = %s AND left_at IS NULL",
            (team_id, player_id),
        )
        if old is None:
            raise ApiError(404, "Игрок не в активном составе", code="not_found")
        await execute(
            conn,
            "UPDATE team_members SET role = %s "
            "WHERE team_id = %s AND player_id = %s AND left_at IS NULL",
            (payload.role, team_id, player_id),
        )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UPDATE_MEMBER_ROLE",
            entity_type="team",
            entity_id=team_id,
            old_values={"player_id": player_id, "role": old["role"]},
            new_values={"player_id": player_id, "role": payload.role},
            request=request,
        )
    return Message(message="Роль в составе обновлена")


# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------
@router.post(
    "/teams/{team_id}/applications",
    response_model=ApplicationOut,
    status_code=status.HTTP_201_CREATED,
    summary="Подать заявку на вступление в команду (игрок)",
    description="Вызывает `sp_submit_application` (проверки бана, дублей и расформирования).",
)
async def submit_application(
    team_id: int,
    payload: ApplicationIn,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> ApplicationOut:
    async with connection() as conn:
        player = await require_player_profile(conn, user)
        await call_procedure(
            conn,
            "sp_submit_application",
            (team_id, player["player_id"], payload.message),
        )
        row = await fetch_one(
            conn,
            """
            SELECT application_id FROM applications
            WHERE team_id = %s AND player_id = %s
            ORDER BY application_id DESC LIMIT 1
            """,
            (team_id, player["player_id"]),
        )
        assert row is not None
        app = await _application_row(conn, row["application_id"])
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="SUBMIT_APPLICATION",
            entity_type="application",
            entity_id=app["application_id"],
            new_values={"team_id": team_id, "player_id": player["player_id"]},
            request=request,
        )
    return ApplicationOut(**app)


@router.get(
    "/teams/{team_id}/applications",
    response_model=ApplicationListOut,
    summary="Заявки команды (капитан / админ)",
)
async def team_applications(
    team_id: int,
    status_filter: str | None = Query(
        default=None, alias="status", pattern="^(pending|approved|rejected|cancelled)$"
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict[str, Any] = Depends(get_current_user),
) -> ApplicationListOut:
    async with connection() as conn:
        await get_team_row(conn, team_id)
        await ensure_team_captain_or_admin(conn, team_id, user)
        where = ["a.team_id = %s"]
        params: list[Any] = [team_id]
        if status_filter:
            where.append("a.status = %s")
            params.append(status_filter)
        where_sql = " WHERE " + " AND ".join(where)
        total = await fetch_one(
            conn, f"SELECT COUNT(*) AS cnt FROM applications a{where_sql}", params
        )
        rows = await fetch_all(
            conn,
            f"""
            SELECT a.application_id, a.team_id, t.name AS team_name, a.player_id,
                   p.nickname, a.message, a.status, a.reviewed_by, a.reviewed_at, a.created_at
            FROM applications a
            JOIN teams t ON t.team_id = a.team_id
            JOIN players p ON p.player_id = a.player_id
            {where_sql}
            ORDER BY a.created_at DESC{paginate(limit, offset)}
            """,
            params,
        )
    return ApplicationListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[ApplicationOut(**row) for row in rows],
    )


@router.get(
    "/applications/me",
    response_model=ApplicationListOut,
    summary="Мои заявки",
)
async def my_applications(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict[str, Any] = Depends(get_current_user),
) -> ApplicationListOut:
    async with connection() as conn:
        player = await require_player_profile(conn, user)
        params: list[Any] = [player["player_id"]]
        total = await fetch_one(
            conn, "SELECT COUNT(*) AS cnt FROM applications a WHERE a.player_id = %s", params
        )
        rows = await fetch_all(
            conn,
            f"""
            SELECT a.application_id, a.team_id, t.name AS team_name, a.player_id,
                   p.nickname, a.message, a.status, a.reviewed_by, a.reviewed_at, a.created_at
            FROM applications a
            JOIN teams t ON t.team_id = a.team_id
            JOIN players p ON p.player_id = a.player_id
            WHERE a.player_id = %s
            ORDER BY a.created_at DESC{paginate(limit, offset)}
            """,
            params,
        )
    return ApplicationListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[ApplicationOut(**row) for row in rows],
    )


@router.post(
    "/applications/{application_id}/approve",
    response_model=Message,
    summary="Принять заявку (капитан / админ)",
    description="Вызывает `sp_approve_application`; игрок добавляется в состав.",
)
async def approve_application(
    application_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        app = await _application_row(conn, application_id)
        await ensure_team_captain_or_admin(conn, app["team_id"], user)
        active = await fetch_one(
            conn,
            "SELECT team_id FROM team_members WHERE player_id = %s AND left_at IS NULL LIMIT 1",
            (app["player_id"],),
        )
        if active:
            raise ApiError(409, "Игрок уже состоит в активной команде", code="active_membership")
        await call_procedure(
            conn, "sp_approve_application", (application_id, user["user_id"])
        )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="APPROVE_APPLICATION",
            entity_type="application",
            entity_id=application_id,
            old_values={"status": app["status"]},
            new_values={"status": "approved", "player_id": app["player_id"]},
            request=request,
        )
    return Message(message="Заявка принята")


@router.post(
    "/applications/{application_id}/reject",
    response_model=Message,
    summary="Отклонить заявку (капитан / админ)",
    description="Вызывает `sp_reject_application`.",
)
async def reject_application(
    application_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        app = await _application_row(conn, application_id)
        await ensure_team_captain_or_admin(conn, app["team_id"], user)
        await call_procedure(conn, "sp_reject_application", (application_id, user["user_id"]))
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="REJECT_APPLICATION",
            entity_type="application",
            entity_id=application_id,
            old_values={"status": app["status"]},
            new_values={"status": "rejected"},
            request=request,
        )
    return Message(message="Заявка отклонена")


@router.post(
    "/applications/{application_id}/cancel",
    response_model=Message,
    summary="Отменить свою заявку",
)
async def cancel_application(
    application_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        app = await _application_row(conn, application_id)
        player = await require_player_profile(conn, user)
        if app["player_id"] != player["player_id"]:
            raise ApiError(403, "Можно отменить только свою заявку", code="forbidden")
        if app["status"] != "pending":
            raise ApiError(409, "Заявка уже обработана", code="already_reviewed")
        await execute(
            conn,
            "UPDATE applications SET status = 'cancelled' WHERE application_id = %s",
            (application_id,),
        )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CANCEL_APPLICATION",
            entity_type="application",
            entity_id=application_id,
            old_values={"status": "pending"},
            new_values={"status": "cancelled"},
            request=request,
        )
    return Message(message="Заявка отменена")
