"""Tournaments: CRUD, registration, status flow, brackets, leaderboard."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status

from ..audit import write_audit
from ..db import call_procedure, connection, execute, fetch_all, fetch_one, paginate
from ..errors import ApiError
from ..helpers import get_tournament_row
from ..schemas import (
    BracketOut,
    BracketRound,
    LeaderboardRow,
    MatchOut,
    Message,
    ParticipantOut,
    RegisterTeamIn,
    TournamentCreate,
    TournamentDetailOut,
    TournamentListOut,
    TournamentOut,
    TournamentStatusIn,
    TournamentUpdate,
)
from ..security import get_current_user, require_roles

router = APIRouter(prefix="/tournaments", tags=["Турниры"])

TOURNAMENT_SELECT = """
SELECT t.*,
       (SELECT COUNT(*) FROM tournament_participants tp
        WHERE tp.tournament_id = t.tournament_id) AS participants_count
FROM tournaments t
"""


async def _participants(conn: Any, tournament_id: int) -> list[dict[str, Any]]:
    rows = await fetch_all(
        conn,
        """
        SELECT tp.team_id, t.name, t.tag, tp.seed, tp.registered_at
        FROM tournament_participants tp
        JOIN teams t ON t.team_id = tp.team_id
        WHERE tp.tournament_id = %s
        ORDER BY tp.seed NULLS LAST, t.name
        """,
        (tournament_id,),
    )
    return [ParticipantOut(**row) for row in rows]


@router.get("", response_model=TournamentListOut, summary="Список турниров с фильтрами")
async def list_tournaments(
    status_filter: str | None = Query(
        default=None,
        alias="status",
        pattern="^(draft|registration|ongoing|finished|cancelled)$",
    ),
    format: str | None = Query(
        default=None, pattern="^(single_elim|double_elim|round_robin)$"
    ),
    q: str | None = None,
    starts_from: str | None = None,
    starts_to: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> TournamentListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if status_filter:
        where.append("t.status = %s")
        params.append(status_filter)
    if format:
        where.append("t.format = %s")
        params.append(format)
    if q:
        where.append("(t.name ILIKE %s OR t.description ILIKE %s)")
        params.extend([f"%{q}%", f"%{q}%"])
    if starts_from:
        where.append("t.starts_at >= %s::timestamptz")
        params.append(starts_from)
    if starts_to:
        where.append("t.starts_at <= %s::timestamptz")
        params.append(starts_to)
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(
            conn, f"SELECT COUNT(*) AS cnt FROM tournaments t{where_sql}", params
        )
        rows = await fetch_all(
            conn,
            TOURNAMENT_SELECT
            + where_sql
            + " ORDER BY t.created_at DESC"
            + paginate(limit, offset),
            params,
        )
    return TournamentListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[TournamentOut(**row) for row in rows],
    )


@router.post(
    "",
    response_model=TournamentDetailOut,
    status_code=status.HTTP_201_CREATED,
    summary="Создать турнир (организатор / админ)",
    description="Вызывает `sp_create_tournament`; начальный статус — `draft`.",
)
async def create_tournament(
    payload: TournamentCreate,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> TournamentDetailOut:
    async with connection() as conn:
        await call_procedure(
            conn,
            "sp_create_tournament",
            (
                payload.name,
                payload.format,
                user["user_id"],
                payload.description,
                payload.prize_pool,
                payload.max_teams,
                payload.starts_at,
                payload.ends_at,
            ),
        )
        row = await fetch_one(
            conn,
            "SELECT tournament_id FROM tournaments WHERE created_by = %s "
            "ORDER BY tournament_id DESC LIMIT 1",
            (user["user_id"],),
        )
        assert row is not None
        tournament_id = row["tournament_id"]
        detail = await _tournament_detail(conn, tournament_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CREATE",
            entity_type="tournament",
            entity_id=tournament_id,
            new_values={"name": payload.name, "format": payload.format},
            request=request,
        )
    return TournamentDetailOut(**detail)


@router.get(
    "/{tournament_id}",
    response_model=TournamentDetailOut,
    summary="Карточка турнира с участниками",
)
async def get_tournament(tournament_id: int) -> TournamentDetailOut:
    async with connection() as conn:
        detail = await _tournament_detail(conn, tournament_id)
    return TournamentDetailOut(**detail)


@router.patch(
    "/{tournament_id}",
    response_model=TournamentOut,
    summary="Редактировать турнир (организатор / админ)",
)
async def update_tournament(
    tournament_id: int,
    payload: TournamentUpdate,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> TournamentOut:
    async with connection() as conn:
        old = await get_tournament_row(conn, tournament_id)
        sets: list[str] = []
        params: list[Any] = []
        for field, value in (
            ("name", payload.name),
            ("description", payload.description),
            ("format", payload.format),
            ("prize_pool", payload.prize_pool),
            ("max_teams", payload.max_teams),
            ("starts_at", payload.starts_at),
            ("ends_at", payload.ends_at),
        ):
            if value is not None:
                sets.append(f"{field} = %s")
                params.append(value)
        if not sets:
            return TournamentOut(**old)
        params.append(tournament_id)
        await execute(
            conn,
            f"UPDATE tournaments SET {', '.join(sets)} WHERE tournament_id = %s",
            params,
        )
        fresh = await get_tournament_row(conn, tournament_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UPDATE",
            entity_type="tournament",
            entity_id=tournament_id,
            old_values=old,
            new_values=fresh,
            request=request,
        )
    return TournamentOut(**fresh)


@router.post(
    "/{tournament_id}/status",
    response_model=Message,
    summary="Сменить статус турнира (организатор / админ)",
    description="Разрешённые переходы проверяет процедура `sp_change_tournament_status`: "
    "draft → registration → ongoing → finished (или cancelled).",
)
async def change_status(
    tournament_id: int,
    payload: TournamentStatusIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> Message:
    async with connection() as conn:
        old = await get_tournament_row(conn, tournament_id)
        await call_procedure(
            conn,
            "sp_change_tournament_status",
            (tournament_id, payload.status, user["user_id"]),
        )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CHANGE_TOURNAMENT_STATUS",
            entity_type="tournament",
            entity_id=tournament_id,
            old_values={"status": old["status"]},
            new_values={"status": payload.status},
            request=request,
        )
    return Message(message=f"Статус турнира: {payload.status}")


@router.get(
    "/{tournament_id}/participants",
    response_model=list[ParticipantOut],
    summary="Участники турнира",
)
async def tournament_participants(tournament_id: int) -> list[ParticipantOut]:
    async with connection() as conn:
        await get_tournament_row(conn, tournament_id)
        return await _participants(conn, tournament_id)


@router.post(
    "/{tournament_id}/register",
    response_model=Message,
    status_code=status.HTTP_201_CREATED,
    summary="Зарегистрировать команду на турнир (капитан / админ)",
    description="Проверяет лимит `max_teams` в транзакции через `sp_register_team` и "
    "триггер `trg_tournament_capacity`, а также отсутствие забаненных игроков.",
)
async def register_team(
    tournament_id: int,
    payload: RegisterTeamIn,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> Message:
    async with connection() as conn:
        tournament = await get_tournament_row(conn, tournament_id)
        team = await fetch_one(
            conn, "SELECT * FROM teams WHERE team_id = %s", (payload.team_id,)
        )
        if team is None:
            raise ApiError(404, "Команда не найдена", code="not_found")
        if team["disbanded_at"] is not None:
            raise ApiError(409, "Команда расформирована", code="team_disbanded")

        is_super = "admin" in user["roles"] or "organizer" in user["roles"]
        if not is_super:
            captain = await fetch_one(
                conn,
                """
                SELECT 1 AS x FROM team_members tm
                JOIN players p ON p.player_id = tm.player_id
                WHERE tm.team_id = %s AND p.user_id = %s
                  AND tm.left_at IS NULL AND tm.role = 'captain'
                """,
                (payload.team_id, user["user_id"]),
            )
            if not captain:
                raise ApiError(403, "Только капитан команды может её зарегистрировать", code="forbidden")

        banned = await fetch_one(
            conn,
            """
            SELECT p.nickname FROM team_members tm
            JOIN players p ON p.player_id = tm.player_id
            WHERE tm.team_id = %s AND tm.left_at IS NULL AND p.is_banned
            LIMIT 1
            """,
            (payload.team_id,),
        )
        if banned:
            raise ApiError(
                403,
                f"Игрок {banned['nickname']} забанен и не может участвовать в турнирах",
                code="player_banned",
            )

        await call_procedure(
            conn,
            "sp_register_team",
            (tournament_id, payload.team_id, payload.seed),
        )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="REGISTER_TEAM",
            entity_type="tournament",
            entity_id=tournament_id,
            new_values={"team_id": payload.team_id, "seed": payload.seed},
            request=request,
        )
        _ = tournament
    return Message(message="Команда зарегистрирована")


@router.delete(
    "/{tournament_id}/participants/{team_id}",
    response_model=Message,
    summary="Снять команду с турнира (организатор / админ)",
)
async def unregister_team(
    tournament_id: int,
    team_id: int,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> Message:
    async with connection() as conn:
        tournament = await get_tournament_row(conn, tournament_id)
        if tournament["status"] not in ("draft", "registration"):
            raise ApiError(
                409,
                "Снять команду можно только до старта турнира",
                code="invalid_status",
            )
        has_matches = await fetch_one(
            conn,
            "SELECT 1 AS x FROM matches WHERE tournament_id = %s "
            "AND (team_a_id = %s OR team_b_id = %s) LIMIT 1",
            (tournament_id, team_id, team_id),
        )
        if has_matches:
            raise ApiError(409, "Для команды уже созданы матчи", code="matches_exist")
        result = await execute(
            conn,
            "DELETE FROM tournament_participants WHERE tournament_id = %s AND team_id = %s",
            (tournament_id, team_id),
        )
        if result == 0:
            raise ApiError(404, "Команда не участвует в турнире", code="not_found")
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UNREGISTER_TEAM",
            entity_type="tournament",
            entity_id=tournament_id,
            old_values={"team_id": team_id},
            request=request,
        )
    return Message(message="Команда снята с турнира")


@router.post(
    "/{tournament_id}/bracket",
    response_model=BracketOut,
    status_code=status.HTTP_201_CREATED,
    summary="Сгенерировать сетку / расписание (организатор / админ)",
    description="Вызывает `sp_generate_bracket`: single_elim, double_elim или round_robin.",
)
async def generate_bracket(
    tournament_id: int,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> BracketOut:
    async with connection() as conn:
        tournament = await get_tournament_row(conn, tournament_id)
        if tournament["format"] in ("single_elim", "double_elim"):
            counted = await fetch_one(
                conn,
                "SELECT COUNT(*) AS cnt FROM tournament_participants WHERE tournament_id = %s",
                (tournament_id,),
            )
            teams = counted["cnt"] if counted else 0
            if teams < 2:
                raise ApiError(409, "Для сетки нужно минимум 2 команды", code="not_enough_teams")
            if teams & (teams - 1):
                raise ApiError(
                    409,
                    "Для elimination-сетки нужно 2, 4, 8, 16... команд",
                    code="invalid_team_count",
                )
        await call_procedure(conn, "sp_generate_bracket", (tournament_id,))
        bracket = await _bracket(conn, tournament_id, tournament["format"])
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="GENERATE_BRACKET",
            entity_type="tournament",
            entity_id=tournament_id,
            new_values={"format": tournament["format"]},
            request=request,
        )
    return bracket


@router.get(
    "/{tournament_id}/bracket",
    response_model=BracketOut,
    summary="Сетка турнира по раундам",
)
async def get_bracket(tournament_id: int) -> BracketOut:
    async with connection() as conn:
        tournament = await get_tournament_row(conn, tournament_id)
        return await _bracket(conn, tournament_id, tournament["format"])


@router.get(
    "/{tournament_id}/leaderboard",
    response_model=list[LeaderboardRow],
    summary="Таблица лидеров турнира",
)
async def leaderboard(tournament_id: int) -> list[LeaderboardRow]:
    async with connection() as conn:
        await get_tournament_row(conn, tournament_id)
        rows = await fetch_all(
            conn,
            """
            WITH stats AS (
                SELECT tp.team_id, t.name AS team_name, t.tag,
                       COUNT(m.match_id)::int AS matches_played,
                       COUNT(*) FILTER (
                           WHERE (m.team_a_id = tp.team_id AND m.score_a > m.score_b)
                              OR (m.team_b_id = tp.team_id AND m.score_b > m.score_a)
                       )::int AS wins,
                       COUNT(*) FILTER (
                           WHERE (m.team_a_id = tp.team_id AND m.score_a < m.score_b)
                              OR (m.team_b_id = tp.team_id AND m.score_b < m.score_a)
                       )::int AS losses,
                       COALESCE(SUM(CASE WHEN m.team_a_id = tp.team_id THEN m.score_a
                                         WHEN m.team_b_id = tp.team_id THEN m.score_b
                                         ELSE 0 END), 0)::int AS score_for,
                       COALESCE(SUM(CASE WHEN m.team_a_id = tp.team_id THEN m.score_b
                                         WHEN m.team_b_id = tp.team_id THEN m.score_a
                                         ELSE 0 END), 0)::int AS score_against
                FROM tournament_participants tp
                JOIN teams t ON t.team_id = tp.team_id
                LEFT JOIN matches m
                  ON m.tournament_id = tp.tournament_id
                 AND (m.team_a_id = tp.team_id OR m.team_b_id = tp.team_id)
                 AND m.status = 'finished'
                WHERE tp.tournament_id = %s
                GROUP BY tp.team_id, t.name, t.tag
            )
            SELECT *, (score_for - score_against) AS score_diff,
                   (wins * 3) AS points
            FROM stats
            ORDER BY points DESC, score_diff DESC, score_for DESC, team_name
            """,
            (tournament_id,),
        )
    return [LeaderboardRow(**row) for row in rows]


async def _tournament_detail(conn: Any, tournament_id: int) -> dict[str, Any]:
    row = await get_tournament_row(conn, tournament_id)
    participants = await _participants(conn, tournament_id)
    return {**row, "participants": participants}


async def _bracket(conn: Any, tournament_id: int, format: str) -> BracketOut:
    rows = await fetch_all(
        conn,
        """
        SELECT m.match_id, m.tournament_id, tr.name AS tournament_name,
               m.round_number, m.match_number,
               m.team_a_id, m.team_b_id,
               ta.name AS team_a_name, tb.name AS team_b_name,
               m.best_of, m.score_a, m.score_b, m.status,
               m.scheduled_at, m.finished_at,
               m.next_match_id, m.next_slot,
               CASE WHEN m.status = 'finished' AND m.score_a > m.score_b THEN m.team_a_id
                    WHEN m.status = 'finished' AND m.score_b > m.score_a THEN m.team_b_id
               END AS winner_team_id,
               CASE WHEN m.status = 'finished' AND m.score_a > m.score_b THEN ta.name
                    WHEN m.status = 'finished' AND m.score_b > m.score_a THEN tb.name
               END AS winner_team_name
        FROM matches m
        JOIN tournaments tr ON tr.tournament_id = m.tournament_id
        LEFT JOIN teams ta ON ta.team_id = m.team_a_id
        LEFT JOIN teams tb ON tb.team_id = m.team_b_id
        WHERE m.tournament_id = %s
        ORDER BY CASE WHEN m.round_number = 0 THEN 999 ELSE m.round_number END NULLS LAST,
                 m.match_number
        """,
        (tournament_id,),
    )
    grouped: dict[int, list[MatchOut]] = {}
    for row in rows:
        round_number = row["round_number"] if row["round_number"] is not None else 0
        grouped.setdefault(round_number, []).append(MatchOut(**row))
    if format == "single_elim":
        # В схеме БД round_number убывает к финалу: N — первый раунд, 1 — финал.
        ordered = sorted(grouped.items(), reverse=True)
    elif format == "round_robin":
        ordered = sorted(grouped.items())
    else:
        # double_elim: grand final (round 0) в конце.
        ordered = sorted(grouped.items(), key=lambda item: (item[0] == 0, item[0]))
    rounds = [
        BracketRound(round_number=number, matches=matches)
        for number, matches in ordered
    ]
    return BracketOut(tournament_id=tournament_id, format=format, rounds=rounds)
