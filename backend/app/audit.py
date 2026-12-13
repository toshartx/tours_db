"""Audit log helpers (append-only table, see db/init/03_triggers.sql)."""

from __future__ import annotations

import ipaddress
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from .db import execute


def normalize_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def client_meta(request: Request | None) -> tuple[str | None, str | None]:
    if request is None:
        return None, None
    ip = normalize_ip(request.client.host if request.client else None)
    user_agent = request.headers.get("user-agent")
    return ip, user_agent


async def write_audit(
    conn: Any,
    *,
    user_id: int | None,
    action: str,
    entity_type: str | None = None,
    entity_id: int | None = None,
    old_values: Any = None,
    new_values: Any = None,
    request: Request | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    req_ip, req_ua = client_meta(request)
    await execute(
        conn,
        """
        INSERT INTO audit_log
            (user_id, action, entity_type, entity_id, old_values, new_values,
             ip_address, user_agent)
        VALUES (%s, %s, %s, %s, %s, %s, %s::inet, %s)
        """,
        (
            user_id,
            action[:50],
            entity_type,
            entity_id,
            Jsonb(jsonable_encoder(old_values)) if old_values is not None else None,
            Jsonb(jsonable_encoder(new_values)) if new_values is not None else None,
            ip_address or req_ip,
            user_agent or req_ua,
        ),
    )
