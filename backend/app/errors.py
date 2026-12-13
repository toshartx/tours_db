"""Unified API errors and PostgreSQL error translation."""

from __future__ import annotations

import logging
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("esports.errors")


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: str | None = None,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.message = message
        self.code = code
        self.details = details
        self.headers = headers or {}
        super().__init__(message)


def _error_body(status: int, message: str, code: str | None, details: Any = None) -> dict:
    body: dict[str, Any] = {"detail": message, "status": status}
    if code:
        body["code"] = code
    if details is not None:
        body["details"] = details
    return body


def _pg_error(exc: psycopg.Error) -> tuple[int, str, str]:
    """Translate common PostgreSQL errors into HTTP errors."""
    message = exc.diag.message_primary if exc.diag and exc.diag.message_primary else str(exc)
    code = "database_error"
    status = 400

    if isinstance(exc, psycopg.errors.UniqueViolation):
        status, code = 409, "unique_violation"
        message = message or "Нарушено ограничение уникальности"
    elif isinstance(exc, psycopg.errors.ForeignKeyViolation):
        status, code = 409, "foreign_key_violation"
        message = message or "Связанная запись не найдена"
    elif isinstance(exc, psycopg.errors.CheckViolation):
        status, code = 422, "check_violation"
    elif isinstance(exc, psycopg.errors.NotNullViolation):
        status, code = 422, "not_null_violation"
    elif isinstance(exc, psycopg.errors.RaiseException):
        # RAISE EXCEPTION inside plpgsql procedures / triggers.
        status, code = 400, "business_rule_violation"
    elif isinstance(exc, psycopg.errors.InsufficientPrivilege):
        status, code = 403, "insufficient_privilege"
    elif isinstance(exc, psycopg.errors.LockNotAvailable):
        status, code = 409, "lock_not_available"
        message = "Ресурс занят другой транзакцией, повторите попытку"

    return status, code, message


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(exc.status_code, exc.message, exc.code, exc.details),
            headers=exc.headers,
        )

    @app.exception_handler(psycopg.Error)
    async def pg_error_handler(_: Request, exc: psycopg.Error) -> JSONResponse:
        status, code, message = _pg_error(exc)
        logger.warning("PostgreSQL error [%s]: %s", code, message)
        return JSONResponse(
            status_code=status,
            content=_error_body(status, message, code),
        )
