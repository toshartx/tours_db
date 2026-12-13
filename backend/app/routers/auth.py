"""Authentication endpoints: registration, login/logout, email, password reset."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response, status

from ..audit import normalize_ip, write_audit
from ..config import settings
from ..db import call_procedure, connection, execute, fetch_one
from ..email import send_email
from ..errors import ApiError
from ..helpers import USER_SELECT, get_user_row, user_dict
from ..schemas import (
    ForgotPasswordIn,
    ForgotPasswordOut,
    LoginIn,
    LogoutOut,
    Message,
    RegisterIn,
    RegisterOut,
    ResetPasswordIn,
    TokenOut,
    UserOut,
    VerifyEmailIn,
)
from ..security import (
    create_token,
    decode_token,
    get_current_user,
    hash_password,
    password_fingerprint,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["Аутентификация"])


async def _record_attempt(
    conn: Any,
    *,
    user_id: int | None,
    username: str,
    success: bool,
    reason: str | None,
    request: Request,
) -> None:
    ip, ua = normalize_ip(request.client.host if request.client else None), request.headers.get(
        "user-agent"
    )
    await execute(
        conn,
        """
        INSERT INTO login_attempts
            (user_id, username, success, failure_reason, ip_address, user_agent)
        VALUES (%s, %s, %s, %s, %s::inet, %s)
        """,
        (user_id, username[:30], success, reason, ip, ua),
    )


async def _send_verification(request: Request, email: str, token: str) -> None:
    link = f"{str(request.base_url).rstrip('/')}/api/v1/auth/verify-email?token={token}"
    await send_email(
        email,
        "Подтверждение email — Киберспортивный портал",
        f"Здравствуйте!\n\nПодтвердите email по ссылке:\n{link}\n\n"
        f"Или передайте токен в POST /api/v1/auth/verify-email:\n{token}\n",
    )


@router.post(
    "/register",
    response_model=RegisterOut,
    status_code=status.HTTP_201_CREATED,
    summary="Регистрация пользователя",
    description=(
        "Создаёт учётную запись и игровой профиль через процедуру БД "
        "`sp_register_user`, назначает роль `player` и отправляет письмо "
        "с подтверждением email."
    ),
)
async def register(payload: RegisterIn, request: Request) -> RegisterOut:
    async with connection() as conn:
        existing = await fetch_one(
            conn,
            """
            SELECT user_id, email, username FROM users
            WHERE lower(email) = lower(%s) OR lower(username) = lower(%s)
            """,
            (payload.email, payload.username),
        )
        if existing:
            field = "email" if existing["email"].lower() == payload.email.lower() else "username"
            raise ApiError(409, f"Пользователь с таким {field} уже существует", code="conflict")

        password_hash = hash_password(payload.password)
        await call_procedure(
            conn,
            "sp_register_user",
            (str(payload.email), payload.username, password_hash, True),
        )
        row = await fetch_one(
            conn,
            USER_SELECT + " WHERE lower(u.email) = lower(%s)",
            (str(payload.email),),
        )
        assert row is not None
        user = user_dict(row)

        token, _ = create_token(
            user["user_id"],
            password_hash,
            token_type="email_verify",
            ttl_minutes=settings.email_token_ttl_minutes,
        )
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="REGISTER",
            entity_type="user",
            entity_id=user["user_id"],
            new_values={"email": user["email"], "username": user["username"]},
            request=request,
        )

    await _send_verification(request, str(payload.email), token)
    return RegisterOut(
        message="Пользователь зарегистрирован. Подтвердите email.",
        user=UserOut(**user),
        email_verification_token=token if settings.expose_tokens else None,
    )


@router.post(
    "/login",
    response_model=TokenOut,
    summary="Вход по username или email",
    description=(
        "Проверяет пароль (argon2id), ограничивает частоту неудачных попыток "
        "(по логину и IP) и пишет попытку в `login_attempts` + `audit_log`."
    ),
)
async def login(payload: LoginIn, request: Request) -> TokenOut:
    login_value = payload.login.strip()
    attempt_key = login_value[:30]
    ip = normalize_ip(request.client.host if request.client else None)
    window = settings.login_rate_window_minutes

    async with connection() as conn:
        rate = await fetch_one(
            conn,
            """
            SELECT COUNT(*) FILTER (WHERE lower(username) = lower(%s)) AS by_login,
                   COUNT(*) FILTER (
                       WHERE %s::inet IS NOT NULL AND ip_address = %s::inet
                   ) AS by_ip
            FROM login_attempts
            WHERE success = FALSE
              AND created_at > now() - (%s || ' minutes')::interval
            """,
            (attempt_key, ip, ip, window),
        )
        ip_limit = settings.login_rate_limit * 4
        if rate and (
            rate["by_login"] >= settings.login_rate_limit or rate["by_ip"] >= ip_limit
        ):
            await _record_attempt(
                conn,
                user_id=None,
                username=attempt_key,
                success=False,
                reason="rate_limited",
                request=request,
            )
            # Persist the failed attempt even though we abort the request below.
            await conn.commit()
            raise ApiError(
                429,
                "Слишком много неудачных попыток входа. Повторите позже.",
                code="rate_limited",
                headers={"Retry-After": str(window * 60)},
            )

        row = await fetch_one(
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
            WHERE u.deleted_at IS NULL
              AND (lower(u.email) = lower(%s) OR lower(u.username) = lower(%s))
            """,
            (login_value, login_value),
        )

        if row is None:
            await _record_attempt(
                conn,
                user_id=None,
                username=attempt_key,
                success=False,
                reason="user_not_found",
                request=request,
            )
            await write_audit(
                conn,
                user_id=None,
                action="LOGIN_FAILED",
                entity_type="user",
                new_values={"login": attempt_key, "reason": "user_not_found"},
                request=request,
            )
            await conn.commit()
            raise ApiError(401, "Неверный логин или пароль", code="invalid_credentials")

        user_id = row["user_id"]
        if not row["is_active"]:
            await _record_attempt(
                conn,
                user_id=user_id,
                username=attempt_key,
                success=False,
                reason="account_disabled",
                request=request,
            )
            await write_audit(
                conn,
                user_id=user_id,
                action="LOGIN_FAILED",
                entity_type="user",
                entity_id=user_id,
                new_values={"reason": "account_disabled"},
                request=request,
            )
            await conn.commit()
            raise ApiError(403, "Учётная запись заблокирована", code="account_disabled")

        if not verify_password(payload.password, row["password_hash"]):
            await _record_attempt(
                conn,
                user_id=user_id,
                username=attempt_key,
                success=False,
                reason="wrong_password",
                request=request,
            )
            await write_audit(
                conn,
                user_id=user_id,
                action="LOGIN_FAILED",
                entity_type="user",
                entity_id=user_id,
                new_values={"reason": "wrong_password"},
                request=request,
            )
            await conn.commit()
            raise ApiError(401, "Неверный логин или пароль", code="invalid_credentials")

        if settings.require_email_verification and not row["email_verified"]:
            await _record_attempt(
                conn,
                user_id=user_id,
                username=attempt_key,
                success=False,
                reason=None,
                request=request,
            )
            await write_audit(
                conn,
                user_id=user_id,
                action="LOGIN_FAILED",
                entity_type="user",
                entity_id=user_id,
                new_values={"reason": "email_not_verified"},
                request=request,
            )
            await conn.commit()
            raise ApiError(
                403,
                "Email не подтверждён. Проверьте почту или запросите письмо повторно.",
                code="email_not_verified",
            )

        await execute(conn, "UPDATE users SET last_login_at = now() WHERE user_id = %s", (user_id,))
        await _record_attempt(
            conn,
            user_id=user_id,
            username=row["username"],
            success=True,
            reason=None,
            request=request,
        )
        await write_audit(
            conn,
            user_id=user_id,
            action="LOGIN",
            entity_type="user",
            entity_id=user_id,
            request=request,
        )

        token, claims = create_token(user_id, row["password_hash"])
        fresh = await get_user_row(conn, user_id)

    return TokenOut(
        access_token=token,
        expires_in=int(claims["exp"]) - int(claims["iat"]),
        user=UserOut(**user_dict(fresh)),
    )


@router.post(
    "/logout",
    response_model=LogoutOut,
    summary="Выход с инвалидацией токена",
    description="Добавляет `jti` текущего access-токена в `revoked_tokens`.",
)
async def logout(
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> LogoutOut:
    claims = user["claims"]
    async with connection() as conn:
        await execute(
            conn,
            """
            INSERT INTO revoked_tokens (jti, user_id, expires_at)
            VALUES (%s::uuid, %s, to_timestamp(%s))
            ON CONFLICT (jti) DO NOTHING
            """,
            (claims["jti"], user["user_id"], claims["exp"]),
        )
        await execute(conn, "DELETE FROM revoked_tokens WHERE expires_at < now()")
        await write_audit(
            conn,
            user_id=user["user_id"],
            action="LOGOUT",
            entity_type="user",
            entity_id=user["user_id"],
            request=request,
        )
    return LogoutOut(message="Сессия завершена", jti=claims["jti"])


@router.get(
    "/verify-email",
    response_model=Message,
    summary="Подтверждение email по ссылке из письма",
)
async def verify_email_get(
    request: Request,
    token: str = Query(..., description="Токен из письма"),
) -> Message:
    return await _verify_email(token, request)


@router.post(
    "/verify-email",
    response_model=Message,
    summary="Подтверждение email токеном",
)
async def verify_email_post(payload: VerifyEmailIn, request: Request) -> Message:
    return await _verify_email(payload.token, request)


async def _verify_email(token: str, request: Request) -> Message:
    claims = decode_token(token, expected_type="email_verify")
    user_id = int(claims["sub"])
    async with connection() as conn:
        row = await fetch_one(
            conn,
            "SELECT user_id, email, email_verified, password_hash FROM users WHERE user_id = %s",
            (user_id,),
        )
        if row is None:
            raise ApiError(404, "Пользователь не найден", code="not_found")
        if claims.get("pwf") != password_fingerprint(row["password_hash"]):
            raise ApiError(401, "Токен недействителен", code="invalid_token")
        if not row["email_verified"]:
            await execute(
                conn,
                "UPDATE users SET email_verified = TRUE WHERE user_id = %s",
                (user_id,),
            )
        await write_audit(
            conn,
            user_id=user_id,
            action="VERIFY_EMAIL",
            entity_type="user",
            entity_id=user_id,
            request=request,
        )
    return Message(message="Email подтверждён")


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Запрос восстановления пароля",
    description="Не раскрывает существование аккаунта. В dev-режиме возвращает reset-токен.",
)
async def forgot_password(payload: ForgotPasswordIn, request: Request) -> ForgotPasswordOut:
    async with connection() as conn:
        row = await fetch_one(
            conn,
            """
            SELECT user_id, email, username, password_hash
            FROM users
            WHERE lower(email) = lower(%s) AND deleted_at IS NULL
            """,
            (str(payload.email),),
        )
        if row is None:
            return ForgotPasswordOut(message="Если аккаунт существует, письмо отправлено")

        token, _ = create_token(
            row["user_id"],
            row["password_hash"],
            token_type="password_reset",
            ttl_minutes=settings.reset_token_ttl_minutes,
        )
        await write_audit(
            conn,
            user_id=row["user_id"],
            action="PASSWORD_RESET_REQUEST",
            entity_type="user",
            entity_id=row["user_id"],
            request=request,
        )

    await send_email(
        row["email"],
        "Восстановление пароля — Киберспортивный портал",
        "Для смены пароля используйте токен:\n\n"
        f"{token}\n\nТокен действует {settings.reset_token_ttl_minutes} минут.",
    )
    return ForgotPasswordOut(
        message="Если аккаунт существует, письмо отправлено",
        reset_token=token if settings.expose_tokens else None,
    )


@router.post(
    "/reset-password",
    response_model=Message,
    summary="Установка нового пароля по reset-токену",
)
async def reset_password(payload: ResetPasswordIn, request: Request) -> Message:
    claims = decode_token(payload.token, expected_type="password_reset")
    user_id = int(claims["sub"])
    async with connection() as conn:
        row = await fetch_one(
            conn,
            "SELECT user_id, password_hash, deleted_at FROM users WHERE user_id = %s",
            (user_id,),
        )
        if row is None or row["deleted_at"] is not None:
            raise ApiError(404, "Пользователь не найден", code="not_found")
        if claims.get("pwf") != password_fingerprint(row["password_hash"]):
            raise ApiError(401, "Токен уже использован", code="invalid_token")

        new_hash = hash_password(payload.new_password)
        await execute(
            conn,
            "UPDATE users SET password_hash = %s WHERE user_id = %s",
            (new_hash, user_id),
        )
        await write_audit(
            conn,
            user_id=user_id,
            action="PASSWORD_RESET",
            entity_type="user",
            entity_id=user_id,
            request=request,
        )
    return Message(message="Пароль изменён. Все старые токены инвалидированы.")


@router.get(
    "/me",
    response_model=UserOut,
    summary="Текущий пользователь",
)
async def me(user: dict[str, Any] = Depends(get_current_user)) -> UserOut:
    return UserOut(**user_dict(user))
