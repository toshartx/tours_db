"""Smoke test against a running API (no external dependencies).

Usage:
    python backend/scripts/smoke_test.py [base_url]

Default base_url: http://localhost:8000
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
FAILED = 0


def call(method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = raw.decode(errors="replace")
        return exc.code, payload


def check(name: str, condition: bool, extra: object = "") -> None:
    global FAILED
    if condition:
        print(f"PASS  {name}")
    else:
        FAILED += 1
        print(f"FAIL  {name}  {extra}")


def main() -> None:
    status, health = call("GET", "/health")
    check("health", status == 200 and health.get("database") == "up", health)

    status, login = call(
        "POST", "/api/v1/auth/login", {"login": "admin", "password": "Password123!"}
    )
    check("admin login", status == 200 and "access_token" in (login or {}), login)
    if status != 200:
        return
    admin = login["access_token"]

    status, me = call("GET", "/api/v1/auth/me", token=admin)
    check("auth/me", status == 200 and me["username"] == "admin" and "admin" in me["roles"], me)

    status, users = call("GET", "/api/v1/users?limit=2", token=admin)
    check("users list", status == 200 and users["total"] >= 10 and len(users["items"]) == 2, users)

    status, tournaments = call("GET", "/api/v1/tournaments")
    check("tournaments public", status == 200 and tournaments["total"] >= 4, tournaments)

    status, team = call("GET", "/api/v1/teams/1")
    check("team card", status == 200 and len(team["members"]) >= 1, team)

    status, match = call("GET", "/api/v1/matches/1")
    check("match card", status == 200 and len(match["games"]) >= 1, match)

    status, stats = call("GET", "/api/v1/analytics/overview")
    check("analytics overview", status == 200 and stats["players"] >= 7, stats)

    status, judge_login = call(
        "POST", "/api/v1/auth/login", {"login": "olga_judge", "password": "Password123!"}
    )
    check("judge login", status == 200, judge_login)
    if status == 200:
        judge = judge_login["access_token"]
        status, tickets = call("GET", "/api/v1/tickets", token=judge)
        check("judge tickets", status == 200 and tickets["total"] >= 5, tickets)
        status, sla = call("GET", "/api/v1/analytics/tickets/sla", token=judge)
        check("tickets SLA", status == 200 and len(sla) >= 5, sla)

    suffix = str(int(time.time()))
    email = f"smoke_{suffix}@example.com"
    username = f"smoke_{suffix}"
    status, reg = call(
        "POST",
        "/api/v1/auth/register",
        {"email": email, "username": username, "password": "Password123!"},
    )
    check("register", status == 201 and reg.get("email_verification_token"), reg)
    if status == 201:
        token = reg["email_verification_token"]
        status, verified = call("GET", f"/api/v1/auth/verify-email?token={token}")
        check("verify email", status == 200, verified)
        status, new_login = call(
            "POST", "/api/v1/auth/login", {"login": username, "password": "Password123!"}
        )
        check("new user login", status == 200, new_login)
        if status == 200:
            user_token = new_login["access_token"]
            status, profile = call("GET", "/api/v1/players/me", token=user_token)
            check("new user player profile", status == 200 and profile["nickname"] == username, profile)
            status, _ = call("POST", "/api/v1/auth/logout", token=user_token)
            check("logout", status == 200)
            status, _ = call("GET", "/api/v1/auth/me", token=user_token)
            check("token revoked after logout", status == 401)

    status, _ = call(
        "POST", "/api/v1/auth/login", {"login": "admin", "password": "definitely-wrong"}
    )
    check("wrong password -> 401", status == 401, status)

    print()
    print("FAILED:", FAILED)
    raise SystemExit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
