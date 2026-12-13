"""Shared SQL helpers (raw SQL only)."""

from __future__ import annotations

from typing import Any

from .db import fetch_one
from .errors import ApiError

USER_SELECT = """
SELECT u.user_id, u.email, u.username, u.is_active, u.email_verified,
       u.last_login_at, u.created_at, u.updated_at, u.deleted_at,
       COALESCE(
           (SELECT array_agg(r.code ORDER BY r.code)
            FROM user_roles ur
            JOIN roles r ON r.role_id = ur.role_id
            WHERE ur.user_id = u.user_id),
           ARRAY[]::varchar[]
       ) AS roles,
       p.player_id, p.nickname, p.country, p.is_banned
FROM users u
LEFT JOIN players p ON p.user_id = u.user_id
"""


def user_dict(row: dict[str, Any]) -> dict[str, Any]:
    roles = list(row.get("roles") or [])
    player = None
    if row.get("player_id") is not None:
        player = {
            "player_id": row["player_id"],
            "nickname": row["nickname"],
            "country": row.get("country"),
            "is_banned": row.get("is_banned"),
        }
    return {
        "user_id": row["user_id"],
        "email": row["email"],
        "username": row["username"],
        "is_active": row["is_active"],
        "email_verified": row["email_verified"],
        "last_login_at": row.get("last_login_at"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row.get("deleted_at"),
        "roles": roles,
        "player": player,
    }


async def get_user_row(conn: Any, user_id: int) -> dict[str, Any]:
    row = await fetch_one(conn, USER_SELECT + " WHERE u.user_id = %s", (user_id,))
    if row is None:
        raise ApiError(404, "Пользователь не найден", code="not_found")
    return row


async def get_team_row(conn: Any, team_id: int) -> dict[str, Any]:
    row = await fetch_one(
        conn,
        """
        SELECT t.*,
               (SELECT COUNT(*) FROM team_members tm
                WHERE tm.team_id = t.team_id AND tm.left_at IS NULL) AS members_count
        FROM teams t WHERE t.team_id = %s
        """,
        (team_id,),
    )
    if row is None:
        raise ApiError(404, "Команда не найдена", code="not_found")
    return row


async def get_tournament_row(conn: Any, tournament_id: int) -> dict[str, Any]:
    row = await fetch_one(
        conn,
        """
        SELECT t.*,
               (SELECT COUNT(*) FROM tournament_participants tp
                WHERE tp.tournament_id = t.tournament_id) AS participants_count
        FROM tournaments t WHERE t.tournament_id = %s
        """,
        (tournament_id,),
    )
    if row is None:
        raise ApiError(404, "Турнир не найден", code="not_found")
    return row


MATCH_SELECT = """
SELECT m.match_id, m.tournament_id, tr.name AS tournament_name,
       m.round_number, m.match_number,
       m.team_a_id, m.team_b_id,
       ta.name AS team_a_name, tb.name AS team_b_name,
       m.best_of, m.score_a, m.score_b, m.status,
       m.scheduled_at, m.finished_at,
       m.next_match_id, m.next_slot,
       CASE
           WHEN m.status = 'finished' AND m.score_a > m.score_b THEN m.team_a_id
           WHEN m.status = 'finished' AND m.score_b > m.score_a THEN m.team_b_id
       END AS winner_team_id,
       CASE
           WHEN m.status = 'finished' AND m.score_a > m.score_b THEN ta.name
           WHEN m.status = 'finished' AND m.score_b > m.score_a THEN tb.name
       END AS winner_team_name
FROM matches m
JOIN tournaments tr ON tr.tournament_id = m.tournament_id
LEFT JOIN teams ta ON ta.team_id = m.team_a_id
LEFT JOIN teams tb ON tb.team_id = m.team_b_id
"""


async def get_match_row(conn: Any, match_id: int) -> dict[str, Any]:
    row = await fetch_one(conn, MATCH_SELECT + " WHERE m.match_id = %s", (match_id,))
    if row is None:
        raise ApiError(404, "Матч не найден", code="not_found")
    return row


async def recalc_match_score(conn: Any, match_id: int) -> None:
    """Aggregate match score from match_games (maps won by each team)."""
    await conn.execute(
        """
        UPDATE matches m
        SET score_a = COALESCE(g.a_wins, 0),
            score_b = COALESCE(g.b_wins, 0)
        FROM (
            SELECT match_id,
                   COUNT(*) FILTER (WHERE score_a > score_b) AS a_wins,
                   COUNT(*) FILTER (WHERE score_b > score_a) AS b_wins
            FROM match_games
            WHERE match_id = %s
            GROUP BY match_id
        ) g
        WHERE m.match_id = g.match_id
        """,
        (match_id,),
    )


async def require_player_profile(conn: Any, user: dict[str, Any]) -> dict[str, Any]:
    row = await fetch_one(
        conn,
        "SELECT * FROM players WHERE user_id = %s",
        (user["user_id"],),
    )
    if row is None:
        raise ApiError(
            409,
            "У пользователя нет игрового профиля",
            code="player_profile_required",
        )
    return row


async def ensure_not_banned(conn: Any, player_id: int) -> None:
    row = await fetch_one(conn, "SELECT is_banned FROM players WHERE player_id = %s", (player_id,))
    if row is None:
        raise ApiError(404, "Игрок не найден", code="not_found")
    if row["is_banned"]:
        raise ApiError(403, "Игрок забанен и не может участвовать в турнирах", code="player_banned")
