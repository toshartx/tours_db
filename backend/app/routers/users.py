"""User administration (CRUD, roles, block/unblock, password reset)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response, status

from ..audit import write_audit
from ..db import call_procedure, connection, execute, fetch_all, fetch_one, paginate
from ..errors import ApiError
from ..helpers import USER_SELECT, get_user_row, user_dict
from ..schemas import (
    AdminResetPasswordIn,
    AssignRoleIn,
    BlockIn,
    Message,
    RoleOut,
    UserCreate,
    UserListOut,
    UserOut,
    UserUpdate,
)
from ..security import get_current_user, hash_password, require_roles

router = APIRouter(prefix="/users", tags=["Пользователи"])


async def _validate_roles(conn: Any, codes: list[str]) -> list[str]:
    codes = list(dict.fromkeys(codes))
    if not codes:
        return []
    rows = await fetch_all(conn, "SELECT code FROM roles WHERE code = ANY(%s)", (codes,))
    known = {row["code"] for row in rows}
    unknown = [code for code in codes if code not in known]
    if unknown:
        raise ApiError(422, f"Неизвестные роли: {', '.join(unknown)}", code="unknown_role")
    return codes


async def _ensure_player_profile(conn: Any, user_id: int, username: str) -> None:
    existing = await fetch_one(conn, "SELECT 1 AS x FROM players WHERE user_id = %s", (user_id,))
    if existing:
        return
    candidate = username[:50]
    conflict = await fetch_one(conn, "SELECT 1 AS x FROM players WHERE nickname = %s", (candidate,))
    if conflict:
        candidate = f"{username[:40]}_{user_id}"[:50]
    await execute(
        conn,
        "INSERT INTO players (user_id, nickname) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (user_id, candidate),
    )
    created = await fetch_one(conn, "SELECT 1 AS x FROM players WHERE user_id = %s", (user_id,))
    if not created:
        raise ApiError(
            409,
            "Не удалось создать игровой профиль: никнейм уже занят",
            code="nickname_conflict",
        )


async def _ensure_admin_remains(conn: Any, target_user_id: int) -> None:
    row = await fetch_one(
        conn,
        """
        SELECT 1 AS x FROM user_roles ur
        JOIN roles r ON r.role_id = ur.role_id
        WHERE r.code = 'admin' AND ur.user_id = %s
        """,
        (target_user_id,),
    )
    if not row:
        return
    other = await fetch_one(
        conn,
        """
        SELECT COUNT(*) AS cnt FROM user_roles ur
        JOIN roles r ON r.role_id = ur.role_id
        WHERE r.code = 'admin' AND ur.user_id <> %s
        """,
        (target_user_id,),
    )
    if not other or other["cnt"] == 0:
        raise ApiError(409, "Нельзя оставить систему без администратора", code="last_admin")


@router.get(
    "",
    response_model=UserListOut,
    summary="Список пользователей (админ)",
    dependencies=[Depends(require_roles("admin"))],
)
async def list_users(
    role: str | None = None,
    is_active: bool | None = None,
    status_filter: str | None = Query(
        default=None, alias="status", pattern="^(active|blocked|deleted)$"
    ),
    search: str | None = None,
    created_from: str | None = None,
    created_to: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> UserListOut:
    where = ["1 = 1"]
    params: list[Any] = []

    if role:
        where.append(
            """EXISTS (SELECT 1 FROM user_roles ur JOIN roles r ON r.role_id = ur.role_id
                       WHERE ur.user_id = u.user_id AND r.code = %s)"""
        )
        params.append(role)
    if is_active is not None:
        where.append("u.is_active = %s")
        params.append(is_active)
    if status_filter == "active":
        where.append("u.deleted_at IS NULL AND u.is_active = TRUE")
    elif status_filter == "blocked":
        where.append("u.deleted_at IS NULL AND u.is_active = FALSE")
    elif status_filter == "deleted":
        where.append("u.deleted_at IS NOT NULL")
    if search:
        where.append("(u.email ILIKE %s OR u.username ILIKE %s)")
        pattern = f"%{search}%"
        params.extend([pattern, pattern])
    if created_from:
        where.append("u.created_at >= %s::timestamptz")
        params.append(created_from)
    if created_to:
        where.append("u.created_at <= %s::timestamptz")
        params.append(created_to)

    where_sql = " WHERE " + " AND ".join(where)

    async with connection() as conn:
        total_row = await fetch_one(conn, f"SELECT COUNT(*) AS cnt FROM users u{where_sql}", params)
        rows = await fetch_all(
            conn,
            USER_SELECT + where_sql + " ORDER BY u.created_at DESC" + paginate(limit, offset),
            params,
        )
    return UserListOut(
        total=total_row["cnt"] if total_row else 0,
        limit=limit,
        offset=offset,
        items=[UserOut(**user_dict(row)) for row in rows],
    )


@router.post(
    "",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    summary="Создание пользователя администратором",
    dependencies=[Depends(require_roles("admin"))],
)
async def create_user(
    payload: UserCreate,
    request: Request,
    admin: dict[str, Any] = Depends(get_current_user),
) -> UserOut:
    async with connection() as conn:
        roles = await _validate_roles(conn, payload.roles)
        existing = await fetch_one(
            conn,
            """
            SELECT 1 AS x FROM users
            WHERE lower(email) = lower(%s) OR lower(username) = lower(%s)
            """,
            (str(payload.email), payload.username),
        )
        if existing:
            raise ApiError(409, "Email или username уже заняты", code="conflict")

        as_player = "player" in roles or payload.nickname is not None
        password_hash = hash_password(payload.password)
        await call_procedure(
            conn,
            "sp_register_user",
            (str(payload.email), payload.username, password_hash, as_player),
        )
        row = await fetch_one(
            conn,
            USER_SELECT + " WHERE lower(u.email) = lower(%s)",
            (str(payload.email),),
        )
        assert row is not None
        user_id = row["user_id"]

        if payload.nickname and as_player:
            await execute(
                conn,
                "UPDATE players SET nickname = %s WHERE user_id = %s",
                (payload.nickname, user_id),
            )
        for code in roles:
            if code == "player" and as_player:
                continue
            await call_procedure(conn, "sp_assign_role", (user_id, code, admin["user_id"]))

        await execute(
            conn,
            "UPDATE users SET is_active = %s, email_verified = %s WHERE user_id = %s",
            (payload.is_active, payload.email_verified, user_id),
        )

        user_row = await get_user_row(conn, user_id)
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="CREATE",
            entity_type="user",
            entity_id=user_id,
            new_values=user_dict(user_row),
            request=request,
        )
    return UserOut(**user_dict(user_row))


@router.get(
    "/{user_id}",
    response_model=UserOut,
    summary="Профиль пользователя (админ)",
    dependencies=[Depends(require_roles("admin"))],
)
async def get_user(user_id: int) -> UserOut:
    async with connection() as conn:
        row = await get_user_row(conn, user_id)
    return UserOut(**user_dict(row))


@router.patch(
    "/{user_id}",
    response_model=UserOut,
    summary="Редактирование пользователя (админ)",
)
async def update_user(
    user_id: int,
    payload: UserUpdate,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> UserOut:
    async with connection() as conn:
        old_row = await get_user_row(conn, user_id)
        old = user_dict(old_row)

        sets: list[str] = []
        params: list[Any] = []
        if payload.email is not None:
            sets.append("email = %s")
            params.append(str(payload.email))
        if payload.username is not None:
            sets.append("username = %s")
            params.append(payload.username)
        if payload.is_active is not None:
            sets.append("is_active = %s")
            params.append(payload.is_active)
        if payload.email_verified is not None:
            sets.append("email_verified = %s")
            params.append(payload.email_verified)

        if sets:
            params.append(user_id)
            await execute(conn, f"UPDATE users SET {', '.join(sets)} WHERE user_id = %s", params)

        if payload.roles is not None:
            new_roles = await _validate_roles(conn, payload.roles)
            if "admin" not in new_roles:
                await _ensure_admin_remains(conn, user_id)
            current = set(old["roles"])
            for code in current - set(new_roles):
                await call_procedure(conn, "sp_revoke_role", (user_id, code, admin["user_id"]))
            for code in set(new_roles) - current:
                await call_procedure(conn, "sp_assign_role", (user_id, code, admin["user_id"]))
            if "player" in new_roles:
                await _ensure_player_profile(conn, user_id, old["username"])

        fresh = await get_user_row(conn, user_id)
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="UPDATE",
            entity_type="user",
            entity_id=user_id,
            old_values=old,
            new_values=user_dict(fresh),
            request=request,
        )
    return UserOut(**user_dict(fresh))


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Логическое удаление пользователя (админ)",
    description="UPDATE users SET deleted_at = now(); триггер выставляет is_active = FALSE "
    "и запрещает удаление последнего администратора.",
)
async def delete_user(
    user_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> Response:
    if user_id == admin["user_id"]:
        raise ApiError(409, "Нельзя удалить собственную учётную запись", code="self_delete")
    async with connection() as conn:
        old_row = await get_user_row(conn, user_id)
        if old_row["deleted_at"] is not None:
            raise ApiError(409, "Пользователь уже удалён", code="already_deleted")
        await execute(conn, "UPDATE users SET deleted_at = now() WHERE user_id = %s", (user_id,))
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="DELETE",
            entity_type="user",
            entity_id=user_id,
            old_values=user_dict(old_row),
            new_values={"deleted_at": "now()"},
            request=request,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{user_id}/block",
    response_model=Message,
    summary="Блокировка учётной записи (админ)",
)
async def block_user(
    user_id: int,
    payload: BlockIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> Message:
    if user_id == admin["user_id"]:
        raise ApiError(409, "Нельзя заблокировать себя", code="self_block")
    async with connection() as conn:
        row = await get_user_row(conn, user_id)
        if row["deleted_at"] is not None:
            raise ApiError(409, "Пользователь удалён", code="already_deleted")
        await execute(conn, "UPDATE users SET is_active = FALSE WHERE user_id = %s", (user_id,))
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="BLOCK_USER",
            entity_type="user",
            entity_id=user_id,
            old_values={"is_active": row["is_active"]},
            new_values={"is_active": False, "reason": payload.reason},
            request=request,
        )
    return Message(message="Учётная запись заблокирована")


@router.post(
    "/{user_id}/unblock",
    response_model=Message,
    summary="Разблокировка учётной записи (админ)",
)
async def unblock_user(
    user_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> Message:
    async with connection() as conn:
        row = await get_user_row(conn, user_id)
        if row["deleted_at"] is not None:
            raise ApiError(409, "Пользователь удалён", code="already_deleted")
        await execute(conn, "UPDATE users SET is_active = TRUE WHERE user_id = %s", (user_id,))
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="UNBLOCK_USER",
            entity_type="user",
            entity_id=user_id,
            old_values={"is_active": row["is_active"]},
            new_values={"is_active": True},
            request=request,
        )
    return Message(message="Учётная запись разблокирована")


@router.post(
    "/{user_id}/reset-password",
    response_model=Message,
    summary="Сброс пароля пользователя администратором",
    description="Старые токены пользователя автоматически инвалидируются (pwf-фингерпринт).",
)
async def reset_user_password(
    user_id: int,
    payload: AdminResetPasswordIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> Message:
    async with connection() as conn:
        row = await get_user_row(conn, user_id)
        await execute(
            conn,
            "UPDATE users SET password_hash = %s WHERE user_id = %s",
            (hash_password(payload.new_password), user_id),
        )
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="ADMIN_RESET_PASSWORD",
            entity_type="user",
            entity_id=user_id,
            old_values={"username": row["username"]},
            new_values={"password_changed": True},
            request=request,
        )
    return Message(message="Пароль пользователя изменён")


@router.get(
    "/{user_id}/roles",
    response_model=list[str],
    summary="Роли пользователя (админ)",
    dependencies=[Depends(require_roles("admin"))],
)
async def get_user_roles(user_id: int) -> list[str]:
    async with connection() as conn:
        row = await get_user_row(conn, user_id)
    return list(row["roles"])


@router.post(
    "/{user_id}/roles",
    response_model=Message,
    summary="Назначить роль (админ)",
)
async def assign_role(
    user_id: int,
    payload: AssignRoleIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> Message:
    async with connection() as conn:
        await get_user_row(conn, user_id)
        await _validate_roles(conn, [payload.role])
        await call_procedure(conn, "sp_assign_role", (user_id, payload.role, admin["user_id"]))
        if payload.role == "player":
            row = await get_user_row(conn, user_id)
            await _ensure_player_profile(conn, user_id, row["username"])
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="ASSIGN_ROLE",
            entity_type="user",
            entity_id=user_id,
            new_values={"role": payload.role},
            request=request,
        )
    return Message(message=f"Роль {payload.role} назначена")


@router.delete(
    "/{user_id}/roles/{role_code}",
    response_model=Message,
    summary="Снять роль (админ)",
)
async def revoke_role(
    user_id: int,
    role_code: str,
    request: Request,
    admin: dict[str, Any] = Depends(require_roles("admin")),
) -> Message:
    async with connection() as conn:
        await get_user_row(conn, user_id)
        await _validate_roles(conn, [role_code])
        if role_code == "admin":
            await _ensure_admin_remains(conn, user_id)
        await call_procedure(conn, "sp_revoke_role", (user_id, role_code, admin["user_id"]))
        await write_audit(
            conn,
            user_id=admin["user_id"],
            action="REVOKE_ROLE",
            entity_type="user",
            entity_id=user_id,
            new_values={"role": role_code},
            request=request,
        )
    return Message(message=f"Роль {role_code} снята")


roles_router = APIRouter(prefix="/roles", tags=["Пользователи"])


@roles_router.get(
    "",
    response_model=list[RoleOut],
    summary="Справочник ролей",
)
async def list_roles() -> list[RoleOut]:
    async with connection() as conn:
        rows = await fetch_all(conn, "SELECT role_id, code, name FROM roles ORDER BY role_id")
    return [RoleOut(**row) for row in rows]
