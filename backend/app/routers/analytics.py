"""Analytics endpoints executing the reviewed raw SQL from db/queries/*.sql."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from .. import queries
from ..db import connection, fetch_all, fetch_one
from ..schemas import (
    BannedPlayerRow,
    CountryStatsRow,
    JudgeWorkloadRow,
    MatchOutcomeRow,
    OverviewStats,
    PendingApplicationsRow,
    TeamScoreRow,
    TicketSLARow,
    TournamentAboveAverageRow,
)
from ..security import require_roles

router = APIRouter(prefix="/analytics", tags=["Аналитика (SQL из db/queries)"])


@router.get(
    "/overview",
    response_model=OverviewStats,
    summary="Сводные показатели портала",
)
async def overview() -> OverviewStats:
    async with connection() as conn:
        row = await fetch_one(conn, queries.OVERVIEW)
    return OverviewStats(**row)


@router.get(
    "/banned-players",
    response_model=list[BannedPlayerRow],
    summary="Забаненные игроки и категории их тикетов",
    description="SQL из `db/queries/06.sql`.",
    dependencies=[Depends(require_roles("judge", "admin"))],
)
async def banned_players() -> list[BannedPlayerRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.BANNED_PLAYERS)
    return [BannedPlayerRow(**row) for row in rows]


@router.get(
    "/tournaments/above-average",
    response_model=list[TournamentAboveAverageRow],
    summary="Турниры с призовым выше среднего и лимитом ≤ 8",
    description="SQL из `db/queries/06.sql`.",
)
async def tournaments_above_average() -> list[TournamentAboveAverageRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.TOURNAMENTS_ABOVE_AVERAGE)
    return [TournamentAboveAverageRow(**row) for row in rows]


@router.get(
    "/teams/pending-applications",
    response_model=list[PendingApplicationsRow],
    summary="Команды и количество ожидающих заявок",
    description="SQL из `db/queries/06.sql`.",
    dependencies=[Depends(require_roles("organizer", "admin"))],
)
async def pending_applications() -> list[PendingApplicationsRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.PENDING_APPLICATIONS)
    return [PendingApplicationsRow(**row) for row in rows]


@router.get(
    "/matches/outcomes",
    response_model=list[MatchOutcomeRow],
    summary="Матчи с расшифровкой стадии и результата",
    description="SQL из `db/queries/06.sql`.",
)
async def match_outcomes() -> list[MatchOutcomeRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.MATCH_OUTCOMES)
    return [MatchOutcomeRow(**row) for row in rows]


@router.get(
    "/judges/workload",
    response_model=list[JudgeWorkloadRow],
    summary="Матрица «судья × категория тикета»",
    description="SQL из `db/queries/06.sql`.",
    dependencies=[Depends(require_roles("judge", "admin"))],
)
async def judges_workload() -> list[JudgeWorkloadRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.JUDGE_WORKLOAD)
    return [JudgeWorkloadRow(**row) for row in rows]


@router.get(
    "/countries",
    response_model=list[CountryStatsRow],
    summary="Статистика игроков по странам",
    description="SQL из `db/queries/06.sql`.",
)
async def country_stats() -> list[CountryStatsRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.COUNTRY_STATS)
    return [CountryStatsRow(**row) for row in rows]


@router.get(
    "/teams/scores",
    response_model=list[TeamScoreRow],
    summary="Команды с суммарным счётом > 10 в завершённых матчах",
    description="SQL из `db/queries/06.sql`.",
)
async def team_scores() -> list[TeamScoreRow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.TEAM_SCORES)
    return [TeamScoreRow(**row) for row in rows]


@router.get(
    "/tickets/sla",
    response_model=list[TicketSLARow],
    summary="SLA-состояние тикетов",
    description="SQL из `db/queries/06.sql`.",
    dependencies=[Depends(require_roles("judge", "admin"))],
)
async def tickets_sla() -> list[TicketSLARow]:
    async with connection() as conn:
        rows = await fetch_all(conn, queries.TICKETS_SLA)
    return [TicketSLARow(**row) for row in rows]
