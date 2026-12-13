"""FastAPI application entrypoint.

Run: uvicorn app.main:app --reload
Swagger UI: http://localhost:8000/docs
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .config import settings
from .db import close_pool, connection, fetch_one, open_pool
from .errors import install_exception_handlers
from .routers import analytics, audit, auth, matches, players, teams, tickets, tournaments, users

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("esports")

DESCRIPTION = """
Бэкенд «Киберспортивного портала» (Сасунов А.А., 453501).

API построен **поверх существующей PostgreSQL-базы** из каталога `db/`:
используются только **чистые SQL-запросы** (`psycopg 3`, без ORM),
хранимые процедуры `db/init/04_proc.sql` и триггеры `db/init/03_triggers.sql`.
Аналитические эндпоинты `/api/v1/analytics/*` выполняют SQL из `db/queries/*.sql`.

### Аутентификация
1. `POST /api/v1/auth/login` (логин `admin`, пароль `Password123!` для демо-данных).
2. Нажмите **Authorize** и вставьте `access_token` (без префикса `Bearer`, Swagger добавит его сам).

### Роли
`player`, `captain`, `judge`, `organizer`, `admin`. Один пользователь может иметь несколько ролей;
капитан/судья/организатор наследуют возможности игрока.

### Ошибки
Единый формат: `{"detail": "...", "status": 400, "code": "..."}`.
"""

TAGS_METADATA = [
    {"name": "Аутентификация", "description": "Регистрация, вход/выход, email, сброс пароля."},
    {"name": "Пользователи", "description": "CRUD пользователей, роли, блокировка (admin)."},
    {"name": "Игроки", "description": "Профили игроков, статистика, баны (судья)."},
    {"name": "Команды", "description": "Команды, составы, заявки на вступление."},
    {"name": "Турниры", "description": "Турниры, регистрация, сетки, таблица лидеров."},
    {"name": "Матчи", "description": "Матчи, счёт по раундам, судейское подтверждение."},
    {"name": "Тикеты", "description": "Жалобы игроков и обработка судьями."},
    {"name": "Аудит", "description": "Журнал действий и попыток входа (только чтение)."},
    {
        "name": "Аналитика (SQL из db/queries)",
        "description": "Готовые сложные запросы из `db/queries/05.sql` и `06.sql`.",
    },
]


@asynccontextmanager
async def lifespan(_: FastAPI):
    await open_pool()
    logger.info("Database pool opened: %s", settings.database_url.split("@")[-1])
    yield
    await close_pool()
    logger.info("Database pool closed")


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    description=DESCRIPTION,
    openapi_tags=TAGS_METADATA,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    contact={"name": "Сасунов Антон Андреевич", "email": "admin@esports.by"},
    license_info={"name": "MIT"},
    swagger_ui_parameters={"persistAuthorization": True, "displayRequestDuration": True},
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=settings.cors_origins_list != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

install_exception_handlers(app)

API_PREFIX = "/api/v1"

app.include_router(auth.router, prefix=API_PREFIX)
app.include_router(users.router, prefix=API_PREFIX)
app.include_router(users.roles_router, prefix=API_PREFIX)
app.include_router(players.router, prefix=API_PREFIX)
app.include_router(teams.router, prefix=API_PREFIX)
app.include_router(tournaments.router, prefix=API_PREFIX)
app.include_router(matches.router, prefix=API_PREFIX)
app.include_router(tickets.router, prefix=API_PREFIX)
app.include_router(audit.router, prefix=API_PREFIX)
app.include_router(analytics.router, prefix=API_PREFIX)


@app.get("/", tags=["Служебные"], summary="Информация об API")
async def root() -> dict[str, str]:
    return {
        "name": settings.app_name,
        "version": __version__,
        "docs": "/docs",
        "openapi": "/openapi.json",
        "health": "/health",
    }


@app.get("/health", tags=["Служебные"], summary="Проверка живости и подключения к БД")
async def health() -> dict[str, str]:
    async with connection() as conn:
        await fetch_one(conn, "SELECT 1 AS ok")
    return {"status": "ok", "database": "up"}
