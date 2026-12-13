"""Matches: schedule, live scores, review flow, cancellation."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status

from ..audit import write_audit
from ..db import call_procedure, connection, execute, fetch_all, fetch_one, paginate
from ..errors import ApiError
from ..helpers import MATCH_SELECT, get_match_row, recalc_match_score
from ..schemas import (
    CancelIn,
    GameOut,
    GameSubmitIn,
    MatchApproveIn,
    MatchCreate,
    MatchDetailOut,
    MatchListOut,
    MatchOut,
    MatchRejectIn,
    MatchUpdate,
    Message,
)
from ..security import get_current_user, is_match_captain, require_roles

router = APIRouter(prefix="/matches", tags=["Матчи"])


def _is_super(user: dict[str, Any]) -> bool:
    return bool({"admin", "organizer"}.intersection(user["roles"]))


async def _game_rows(conn: Any, match_id: int) -> list[dict[str, Any]]:
    return await fetch_all(
        conn,
        """
        SELECT mg.match_id, mg.game_number, mg.map_name, mg.score_a, mg.score_b,
               mg.submitted_by, mg.approved_by, mg.approved_at,
               CASE WHEN mg.score_a > mg.score_b THEN m.team_a_id
                    WHEN mg.score_b > mg.score_a THEN m.team_b_id
               END AS winner_team_id
        FROM match_games mg
        JOIN matches m ON m.match_id = mg.match_id
        WHERE mg.match_id = %s
        ORDER BY mg.game_number
        """,
        (match_id,),
    )


async def _match_detail(conn: Any, match_id: int) -> dict[str, Any]:
    row = await get_match_row(conn, match_id)
    games = await _game_rows(conn, match_id)
    return {**row, "games": [GameOut(**game) for game in games]}


async def _ensure_can_manage_match(conn: Any, match_id: int, user: dict[str, Any]) -> None:
    if _is_super(user):
        return
    if not await is_match_captain(conn, match_id, user):
        raise ApiError(
            403,
            "Действие доступно капитану одной из команд матча",
            code="forbidden",
        )


@router.get("", response_model=MatchListOut, summary="Список матчей с фильтрами")
async def list_matches(
    tournament_id: int | None = None,
    status_filter: str | None = Query(
        default=None,
        alias="status",
        pattern="^(scheduled|live|pending_review|finished|cancelled)$",
    ),
    team_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> MatchListOut:
    where = ["1 = 1"]
    params: list[Any] = []
    if tournament_id is not None:
        where.append("m.tournament_id = %s")
        params.append(tournament_id)
    if status_filter:
        where.append("m.status = %s")
        params.append(status_filter)
    if team_id is not None:
        where.append("(m.team_a_id = %s OR m.team_b_id = %s)")
        params.extend([team_id, team_id])
    if date_from:
        where.append("m.scheduled_at >= %s::timestamptz")
        params.append(date_from)
    if date_to:
        where.append("m.scheduled_at <= %s::timestamptz")
        params.append(date_to)
    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total = await fetch_one(
            conn, f"SELECT COUNT(*) AS cnt FROM matches m{where_sql}", params
        )
        rows = await fetch_all(
            conn,
            MATCH_SELECT
            + where_sql
            + " ORDER BY m.scheduled_at NULLS LAST, m.match_id"
            + paginate(limit, offset),
            params,
        )
    return MatchListOut(
        total=total["cnt"] if total else 0,
        limit=limit,
        offset=offset,
        items=[MatchOut(**row) for row in rows],
    )


@router.get("/{match_id}", response_model=MatchDetailOut, summary="Карточка матча с раундами")
async def get_match(match_id: int) -> MatchDetailOut:
    async with connection() as conn:
        detail = await _match_detail(conn, match_id)
    return MatchDetailOut(**detail)


@router.post(
    "",
    response_model=MatchDetailOut,
    status_code=status.HTTP_201_CREATED,
    summary="Создать матч вручную (организатор / админ)",
)
async def create_match(
    payload: MatchCreate,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> MatchDetailOut:
    async with connection() as conn:
        tournament = await fetch_one(
            conn, "SELECT * FROM tournaments WHERE tournament_id = %s", (payload.tournament_id,)
        )
        if tournament is None:
            raise ApiError(404, "Турнир не найден", code="not_found")
        if payload.team_a_id is not None and payload.team_b_id is not None:
            if payload.team_a_id == payload.team_b_id:
                raise ApiError(422, "Команды в матче должны различаться", code="same_teams")
        for team_id in (payload.team_a_id, payload.team_b_id):
            if team_id is None:
                continue
            participant = await fetch_one(
                conn,
                "SELECT 1 AS x FROM tournament_participants "
                "WHERE tournament_id = %s AND team_id = %s",
                (payload.tournament_id, team_id),
            )
            if participant is None:
                raise ApiError(422, "Команда не зарегистрирована в турнире", code="not_participant")

        row = await fetch_one(
            conn,
            """
            INSERT INTO matches
                (tournament_id, round_number, match_number, team_a_id, team_b_id,
                 best_of, scheduled_at, next_match_id, next_slot)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING match_id
            """,
            (
                payload.tournament_id,
                payload.round_number,
                payload.match_number,
                payload.team_a_id,
                payload.team_b_id,
                payload.best_of,
                payload.scheduled_at,
                payload.next_match_id,
                payload.next_slot,
            ),
        )
        assert row is not None
        detail = await _match_detail(conn, row["match_id"])
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CREATE",
            entity_type="match",
            entity_id=row["match_id"],
            new_values={
                "tournament_id": payload.tournament_id,
                "team_a_id": payload.team_a_id,
                "team_b_id": payload.team_b_id,
            },
            request=request,
        )
    return MatchDetailOut(**detail)


@router.patch(
    "/{match_id}",
    response_model=MatchDetailOut,
    summary="Редактировать матч (организатор / админ)",
)
async def update_match(
    match_id: int,
    payload: MatchUpdate,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("organizer", "admin")),
) -> MatchDetailOut:
    async with connection() as conn:
        old = await get_match_row(conn, match_id)
        fields = payload.model_dump(exclude_unset=True)
        if "team_a_id" in fields and "team_b_id" in fields:
            if fields["team_a_id"] is not None and fields["team_a_id"] == fields["team_b_id"]:
                raise ApiError(422, "Команды в матче должны различаться", code="same_teams")
        if not fields:
            return MatchDetailOut(**{**old, "games": []})

        sets = ", ".join(f"{field} = %s" for field in fields)
        params = list(fields.values()) + [match_id]
        await execute(conn, f"UPDATE matches SET {sets} WHERE match_id = %s", params)
        detail = await _match_detail(conn, match_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="UPDATE",
            entity_type="match",
            entity_id=match_id,
            old_values=old,
            new_values=fields,
            request=request,
        )
    return MatchDetailOut(**detail)


@router.post(
    "/{match_id}/start",
    response_model=MatchDetailOut,
    summary="Начать матч: scheduled → live (капитан / организатор)",
)
async def start_match(
    match_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> MatchDetailOut:
    async with connection() as conn:
        match = await get_match_row(conn, match_id)
        await _ensure_can_manage_match(conn, match_id, user)
        if match["status"] != "scheduled":
            raise ApiError(409, f"Нельзя начать матч в статусе {match['status']}", code="invalid_status")
        await execute(conn, "UPDATE matches SET status = 'live' WHERE match_id = %s", (match_id,))
        detail = await _match_detail(conn, match_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="START_MATCH",
            entity_type="match",
            entity_id=match_id,
            old_values={"status": "scheduled"},
            new_values={"status": "live"},
            request=request,
        )
    return MatchDetailOut(**detail)


@router.post(
    "/{match_id}/games",
    response_model=MatchDetailOut,
    summary="Внести счёт раунда (капитан / организатор)",
    description="Вызывает `sp_submit_game_score` (upsert незаверенных раундов) и "
    "пересчитывает счёт матча по победам в раундах.",
)
async def submit_game(
    match_id: int,
    payload: GameSubmitIn,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> MatchDetailOut:
    async with connection() as conn:
        match = await get_match_row(conn, match_id)
        await _ensure_can_manage_match(conn, match_id, user)
        if match["status"] in ("finished", "cancelled"):
            raise ApiError(409, "Матч завершён или отменён", code="invalid_status")
        if match["team_a_id"] is None or match["team_b_id"] is None:
            raise ApiError(409, "В матче ещё не определены обе команды", code="teams_not_ready")

        existing = await fetch_one(
            conn,
            "SELECT approved_by FROM match_games WHERE match_id = %s AND game_number = %s",
            (match_id, payload.game_number),
        )
        if existing and existing["approved_by"] is not None:
            raise ApiError(409, "Раунд уже утверждён судьёй", code="game_approved")

        await call_procedure(
            conn,
            "sp_submit_game_score",
            (
                match_id,
                payload.game_number,
                payload.map_name,
                payload.score_a,
                payload.score_b,
                user["user_id"],
            ),
        )
        await recalc_match_score(conn, match_id)
        await execute(
            conn,
            "UPDATE matches SET status = 'live' WHERE match_id = %s AND status = 'scheduled'",
            (match_id,),
        )
        detail = await _match_detail(conn, match_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="SUBMIT_GAME_SCORE",
            entity_type="match",
            entity_id=match_id,
            new_values={
                "game_number": payload.game_number,
                "map_name": payload.map_name,
                "score_a": payload.score_a,
                "score_b": payload.score_b,
            },
            request=request,
        )
    return MatchDetailOut(**detail)


@router.post(
    "/{match_id}/submit",
    response_model=MatchDetailOut,
    summary="Отправить результат на подтверждение: live → pending_review",
)
async def submit_result(
    match_id: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> MatchDetailOut:
    async with connection() as conn:
        match = await get_match_row(conn, match_id)
        await _ensure_can_manage_match(conn, match_id, user)
        if match["status"] != "live":
            raise ApiError(409, "Отправить можно только live-матч", code="invalid_status")
        games = await fetch_one(
            conn, "SELECT COUNT(*) AS cnt FROM match_games WHERE match_id = %s", (match_id,)
        )
        if not games or games["cnt"] == 0:
            raise ApiError(409, "Нет внесённых раундов", code="no_games")
        await recalc_match_score(conn, match_id)
        await execute(
            conn,
            "UPDATE matches SET status = 'pending_review' WHERE match_id = %s",
            (match_id,),
        )
        detail = await _match_detail(conn, match_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="SUBMIT_MATCH_RESULT",
            entity_type="match",
            entity_id=match_id,
            old_values={"status": "live"},
            new_values={"status": "pending_review"},
            request=request,
        )
    return MatchDetailOut(**detail)


@router.post(
    "/{match_id}/approve",
    response_model=MatchDetailOut,
    summary="Утвердить результат матча (судья / админ)",
    description="Утверждает раунды и вызывает `sp_finish_match` (или `sp_finish_match_de` "
    "для double_elim), который определяет победителя и продвигает его по сетке.",
)
async def approve_match(
    match_id: int,
    payload: MatchApproveIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> MatchDetailOut:
    async with connection() as conn:
        match = await get_match_row(conn, match_id)
        if match["status"] not in ("live", "pending_review"):
            raise ApiError(
                409,
                "Утвердить можно только live / pending_review матч",
                code="invalid_status",
            )
        score_a = payload.score_a if payload.score_a is not None else match["score_a"]
        score_b = payload.score_b if payload.score_b is not None else match["score_b"]

        games = await fetch_one(
            conn, "SELECT COUNT(*) AS cnt FROM match_games WHERE match_id = %s", (match_id,)
        )
        if (not games or games["cnt"] == 0) and payload.score_a is None and payload.score_b is None:
            raise ApiError(
                409,
                "Нет раундов и не передан итоговый счёт — утверждать нечего",
                code="no_result",
            )

        await execute(
            conn,
            "UPDATE match_games SET approved_by = %s WHERE match_id = %s AND approved_by IS NULL",
            (user["user_id"], match_id),
        )

        tournament = await fetch_one(
            conn,
            "SELECT format FROM tournaments WHERE tournament_id = %s",
            (match["tournament_id"],),
        )
        proc = "sp_finish_match_de" if tournament and tournament["format"] == "double_elim" else "sp_finish_match"
        await call_procedure(conn, proc, (match_id, score_a, score_b))

        detail = await _match_detail(conn, match_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="APPROVE_MATCH",
            entity_type="match",
            entity_id=match_id,
            old_values={"status": match["status"], "score_a": match["score_a"], "score_b": match["score_b"]},
            new_values={"status": "finished", "score_a": score_a, "score_b": score_b},
            request=request,
        )
    return MatchDetailOut(**detail)


@router.post(
    "/{match_id}/reject",
    response_model=MatchDetailOut,
    summary="Отклонить результат: pending_review → live (судья / админ)",
)
async def reject_match(
    match_id: int,
    payload: MatchRejectIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "admin")),
) -> MatchDetailOut:
    async with connection() as conn:
        match = await get_match_row(conn, match_id)
        if match["status"] != "pending_review":
            raise ApiError(409, "Отклонить можно только pending_review матч", code="invalid_status")
        await execute(
            conn,
            "UPDATE matches SET status = 'live' WHERE match_id = %s",
            (match_id,),
        )
        await execute(
            conn,
            "UPDATE match_games SET approved_by = NULL WHERE match_id = %s",
            (match_id,),
        )
        detail = await _match_detail(conn, match_id)
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="REJECT_MATCH",
            entity_type="match",
            entity_id=match_id,
            old_values={"status": "pending_review"},
            new_values={"status": "live", "reason": payload.reason},
            request=request,
        )
    return MatchDetailOut(**detail)


@router.post(
    "/{match_id}/cancel",
    response_model=Message,
    summary="Отменить матч с указанием причины (судья / организатор / админ)",
    description="Вызывает `sp_cancel_match` (пишет причину в audit_log).",
)
async def cancel_match(
    match_id: int,
    payload: CancelIn,
    request: Request,
    user: dict[str, Any] = Depends(require_roles("judge", "organizer", "admin")),
) -> Message:
    async with connection() as conn:
        await get_match_row(conn, match_id)
        await call_procedure(conn, "sp_cancel_match", (match_id, payload.reason, user["user_id"]))
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="CANCEL_MATCH",
            entity_type="match",
            entity_id=match_id,
            new_values={"reason": payload.reason},
            request=request,
        )
    return Message(message="Матч отменён")
