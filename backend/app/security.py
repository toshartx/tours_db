"""Password hashing, JWT tokens, authentication and RBAC dependencies."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import settings
from .db import connection, fetch_one
from .errors import ApiError

# argon2id parameters (OWASP-friendly defaults).
password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

# Roles implied by holding a role (requirements: organizer/judge/captain inherit player).
ROLE_IMPLIES: dict[str, set[str]] = {
    "admin": {"admin", "organizer", "judge", "captain", "player"},
    "organizer": {"organizer", "player"},
    "judge": {"judge", "player"},
    "captain": {"captain", "player"},
    "player": {"player"},
}


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def password_fingerprint(password_hash: str) -> str:
    """Short fingerprint embedded into tokens; changes invalidate old tokens."""
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def create_token(
    user_id: int,
    password_hash: str,
    *,
    token_type: str = "access",
    ttl_minutes: int | None = None,
    extra: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    now = datetime.now(UTC)
    if ttl_minutes is None:
        ttl_minutes = settings.access_token_ttl_minutes
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "jti": str(uuid.uuid4()),
        "type": token_type,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl_minutes)).timestamp()),
        "pwf": password_fingerprint(password_hash),
    }
    if extra:
        claims.update(extra)
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, claims


def decode_token(token: str, expected_type: str = "access") -> dict[str, Any]:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub", "jti"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(401, "Срок действия токена истёк", code="token_expired") from exc
    except jwt.PyJWTError as exc:
        raise ApiError(401, "Некорректный токен", code="invalid_token") from exc

    if claims.get("type") != expected_type:
        raise ApiError(401, "Неверный тип токена", code="invalid_token_type")
    return claims


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any]:
    if credentials is None or not credentials.credentials:
        raise ApiError(401, "Требуется авторизация", code="unauthorized")

    claims = decode_token(credentials.credentials)

    async with connection() as conn:
        user = await fetch_one(
            conn,
            """
            SELECT u.user_id, u.email, u.username, u.password_hash, u.is_active,
                   u.email_verified, u.last_login_at, u.created_at, u.updated_at,
                   u.deleted_at,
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
            WHERE u.user_id = %s
            """,
            (int(claims["sub"]),),
        )
        if user is None or user["deleted_at"] is not None:
            raise ApiError(401, "Пользователь не найден или удалён", code="user_not_found")
        if not user["is_active"]:
            raise ApiError(403, "Учётная запись заблокирована", code="account_disabled")
        if claims.get("pwf") != password_fingerprint(user["password_hash"]):
            raise ApiError(401, "Токен отозван (пароль изменён)", code="token_revoked")

        revoked = await fetch_one(
            conn, "SELECT 1 AS x FROM revoked_tokens WHERE jti = %s::uuid", (claims["jti"],)
        )
        if revoked:
            raise ApiError(401, "Токен отозван", code="token_revoked")

    user.pop("password_hash", None)
    user["roles"] = list(user["roles"] or [])
    user["claims"] = claims
    return user


def effective_roles(roles: list[str]) -> set[str]:
    result: set[str] = set()
    for role in roles:
        result |= ROLE_IMPLIES.get(role, {role})
    return result


def require_roles(*required: str):
    """Dependency factory: access if the user effectively holds any required role."""

    async def dependency(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if not effective_roles(user["roles"]).intersection(required):
            raise ApiError(
                403,
                f"Недостаточно прав. Требуется роль: {', '.join(required)}",
                code="forbidden",
            )
        return user

    return dependency


async def is_admin(user: dict[str, Any]) -> bool:
    return "admin" in user["roles"] or "organizer" in user["roles"]


async def ensure_team_captain_or_admin(conn: Any, team_id: int, user: dict[str, Any]) -> None:
    if "admin" in user["roles"] or "organizer" in user["roles"]:
        return
    row = await fetch_one(
        conn,
        """
        SELECT 1 AS x
        FROM team_members tm
        JOIN players p ON p.player_id = tm.player_id
        WHERE tm.team_id = %s AND p.user_id = %s
          AND tm.left_at IS NULL AND tm.role = 'captain'
        """,
        (team_id, user["user_id"]),
    )
    if not row:
        raise ApiError(403, "Действие доступно только капитану команды", code="forbidden")


async def is_match_captain(conn: Any, match_id: int, user: dict[str, Any]) -> bool:
    row = await fetch_one(
        conn,
        """
        SELECT 1 AS x
        FROM matches m
        JOIN players p ON p.user_id = %s
        JOIN team_members tm
          ON tm.player_id = p.player_id
         AND tm.team_id IN (m.team_a_id, m.team_b_id)
         AND tm.left_at IS NULL
         AND tm.role = 'captain'
        WHERE m.match_id = %s
        """,
        (user["user_id"], match_id),
    )
    return bool(row)
