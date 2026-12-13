# Гайд по проекту

«Киберспортивный портал» — учебный backend киберспортивной платформы: пользователи и роли, команды и заявки, турниры и сетки, матчи и судейство, тикеты (жалобы), аудит действий.

- Требования: [`requirements.md`](../requirements.md)
- Модель БД: [`model.md`](../model.md), нормализация: [`normalize_model.md`](../normalize_model.md)
- Запуск: [`RUN.md`](RUN.md)

---

## 1. Технологический стек

| Слой | Технология | Почему |
|---|---|---|
| HTTP API | FastAPI (Python 3.11+) | быстрый старт, автоматический OpenAPI/Swagger |
| Доступ к БД | `psycopg 3` (async pool) | **чистый SQL**, без ORM; полный контроль над запросами |
| БД | PostgreSQL 16 | транзакции, триггеры, хранимые процедуры, JSONB, `INET` |
| Пароли | `argon2-cffi` | argon2id, параметры OWASP |
| Токены | PyJWT (HS256) | access/email/reset токены |
| Валидация | Pydantic v2 | схемы запросов/ответов и документация |
| Контейнеры | Docker Compose | воспроизводимый запуск БД + API |

Принципиальное решение: **никакого ORM**. Все запросы — параметризованный SQL, а часть операций выполняется хранимыми процедурами БД из `db/init/04_proc.sql`. Аналитика использует готовые запросы из `db/queries/*.sql`.

---

## 2. Структура репозитория

```text
.
├── db/
│   ├── docker-compose.yaml        # только PostgreSQL + pgAdmin
│   ├── postgre.env                # креды БД / pgAdmin
│   ├── init.sh                    # ручной прогон init-скриптов (опционально)
│   ├── init/
│   │   ├── 01_schema.sql          # таблицы, индексы, FK
│   │   ├── 02_seed.sql            # демо-данные (пароль Password123!)
│   │   ├── 03_triggers.sql        # триггеры
│   │   ├── 04_proc.sql            # процедуры и функции
│   │   └── 05_api.sql             # revoked_tokens для logout
│   └── queries/                   # сложные SQL-запросы (05/06) и тесты триггеров
├── backend/
│   ├── app/
│   │   ├── main.py                # FastAPI app, CORS, Swagger, /health
│   │   ├── config.py              # настройки из .env
│   │   ├── db.py                  # пул psycopg + SQL-хелперы
│   │   ├── security.py            # argon2, JWT, RBAC, зависимости
│   │   ├── audit.py               # запись audit_log
│   │   ├── helpers.py             # общие SELECT-хелперы
│   │   ├── queries.py             # SQL из db/queries для analytics
│   │   ├── schemas.py             # Pydantic-модели
│   │   ├── errors.py              # единый формат ошибок, маппинг ошибок PG
│   │   ├── email.py               # SMTP или лог
│   │   └── routers/
│   │       ├── auth.py            # регистрация/вход/email/пароль
│   │       ├── users.py           # CRUD пользователей, роли
│   │       ├── players.py         # игроки, баны
│   │       ├── teams.py           # команды, составы, заявки
│   │       ├── tournaments.py     # турниры, регистрация, сетки, leaderboard
│   │       ├── matches.py         # матчи, раунды, approve/reject
│   │       ├── tickets.py         # тикеты
│   │       ├── audit.py           # audit_log, login_attempts
│   │       └── analytics.py       # SQL из db/queries
│   ├── requirements.txt
│   ├── Dockerfile
│   ├── .env.example
│   └── .dockerignore
├── docs/
│   ├── RUN.md                     # запуск
│   ├── PROJECT.md                 # этот файл
│   └── openapi.json               # статический экспорт Swagger/OpenAPI
├── docker-compose.yaml            # полный стек: postgres + backend (+ pgadmin)
└── Makefile
```

---

## 3. Архитектура

```text
HTTP-клиент / Swagger
        │
        ▼
FastAPI router (валидация Pydantic, RBAC)
        │
        ▼
security.py  ── JWT, argon2, проверка ролей, revoked_tokens
audit.py     ── INSERT INTO audit_log
        │
        ▼
helpers.py / db.py  ── параметризованный SQL, пул соединений
        │
        ▼
PostgreSQL
  ├── таблицы + индексы + FK
  ├── триггеры (инварианты, защита аудита)
  ├── хранимые процедуры (бизнес-операции)
  └── audit_log / login_attempts / revoked_tokens
```

Слои намеренно тонкие: роутер отвечает за HTTP-контракт и проверку прав, БД — за целостность и атомарность. Например, регистрация команды делает `CALL sp_create_team(...)`, а лимит участников турнира проверяется и в процедуре, и триггером.

### Транзакционность

`psycopg`-пул отдаёт соединение через `async with connection()`. При успехе — `COMMIT`, при исключении — `ROLLBACK`. Поэтому многошаговые операции (создание пользователя + профиль игрока + роли + аудит) выполняются атомарно.

---

## 4. Интеграция с БД

### 4.1. Как приложение подключается к БД

```text
backend/.env / docker-compose environment
        │  DATABASE_URL=postgresql://db_user:1111@.../esports
        ▼
app/config.py        pydantic-settings читает переменные окружения
        ▼
app/db.py            AsyncConnectionPool (psycopg 3) + dict_row
        ▼
routers/*.py         connection() → fetch_one / fetch_all / execute / call_procedure
        ▼
PostgreSQL           чистый SQL, процедуры, триггеры
```

- **Строка подключения** задаётся переменной `DATABASE_URL` (см. `backend/.env.example`).
  При локальном запуске — `localhost:5432`, внутри `docker compose` — хост `postgres`.
- **Пул соединений** создаётся один раз при старте приложения в `lifespan` (`app/main.py`):
  `await open_pool()` → `AsyncConnectionPool.open(wait=True, timeout=30)`, при остановке — `close_pool()`.
  Размер пула: `DB_POOL_MIN_SIZE`/`DB_POOL_MAX_SIZE` (по умолчанию 1/10).
- **Фабрика строк** — `psycopg.rows.dict_row`, поэтому каждый запрос возвращает `dict`,
  а не кортеж; это упрощает маппинг в Pydantic-схемы.
- **Транзакции** — контекстный менеджер `connection()` берёт соединение из пула:
  при выходе без исключения psycopg делает `COMMIT`, при исключении — `ROLLBACK`.
  Поэтому многошаговые операции (пользователь + профиль + роли + аудит) атомарны.
- **Запросы** — только параметризованные (`%s`), без конкатенации пользовательских данных.
  Хелперы: `fetch_one`, `fetch_all`, `execute` (возвращает `rowcount`), `call_procedure`
  (`CALL sp_name(...)`). ORM не используется.
- **Ошибки PostgreSQL** транслируются в HTTP в `app/errors.py`
  (`unique_violation → 409`, `check_violation → 422`, `RAISE EXCEPTION` → 400/403/409).
- **Проверка связи** — `GET /health` выполняет `SELECT 1` через тот же пул.

В Docker-стеке `docker-compose.yaml` поднимает `postgres` с init-скриптами из `db/init/`
и передаёт backend переменную:

```yaml
DATABASE_URL: postgresql://db_user:1111@postgres:5432/esports
```

Backend стартует только после `healthcheck` PostgreSQL (`depends_on: condition: service_healthy`).

### 4.2. Таблицы

Используются все 14 таблиц модели: `roles`, `users`, `user_roles`, `players`, `teams`, `team_members`, `applications`, `tournaments`, `tournament_participants`, `matches`, `match_games`, `tickets`, `audit_log`, `login_attempts`. Дополнительно создана служебная `revoked_tokens` (отзыв JWT, ТЗ п.1).

### 4.3. Хранимые процедуры

| Процедура | Где используется |
|---|---|
| `sp_register_user` | `POST /auth/register`, `POST /users` |
| `sp_assign_role` / `sp_revoke_role` | управление ролями `POST/DELETE /users/{id}/roles` |
| `sp_create_team` | `POST /teams` (создатель → капитан, команда, роль) |
| `sp_submit_application` | `POST /teams/{id}/applications` |
| `sp_approve_application` / `sp_reject_application` | `POST /applications/{id}/approve|reject` |
| `sp_leave_team` / `sp_kick_player` | выход и удаление из состава |
| `sp_create_ticket` / `sp_assign_ticket` | создание и назначение тикетов |
| `sp_create_tournament` / `sp_change_tournament_status` | создание турнира и переходы статусов |
| `sp_register_team` | регистрация команды на турнир (лимит `max_teams`) |
| `sp_generate_bracket` | генерация single_elim / double_elim / round_robin |
| `sp_submit_game_score` | ввод счёта раунда (upsert, пока не утверждён) |
| `sp_finish_match` / `sp_finish_match_de` | утверждение результата, продвижение победителя |
| `sp_cancel_match` | отмена матча с причиной |
| `sp_ban_player` | бан игрока + закрытие его тикетов |

Нумерация раундов в `sp_create_single_elim_bracket`/`sp_create_double_elim_bracket`:
**1 — финал**, `v_rounds` — первый раунд (так же устроен сид турнира 1). API требует для
elimination-сетки 2, 4, 8, 16… команд — иначе процедура оставила бы часть матчей без участников.

### 4.4. Триггеры (инварианты на уровне БД)

| Триггер | Инвариант |
|---|---|
| `trg_users_updated_at` | `updated_at = now()` при UPDATE |
| `trg_tickets_resolved_at` | `resolved_at` выставляется/сбрасывается по статусу |
| `trg_teams_disband` | роспуск команды закрывает активные членства |
| `trg_tournament_capacity` | нельзя превысить `max_teams` (с блокировкой строки) |
| `trg_match_games_approved_at` | `approved_at` согласован с `approved_by` |
| `trg_no_double_active_membership` | нет двух активных членств в одной команде |
| `trg_match_games_to_pending_review` | после нужного числа утверждённых карт матч → `pending_review` |
| `trg_users_soft_delete` | soft delete выключает пользователя и защищает последнего админа |
| `trg_audit_log_immutable` | `audit_log` нельзя UPDATE/DELETE (ТЗ п.13) |

### 4.5. Аналитика из `db/queries`

`backend/app/queries.py` содержит SQL, разработанный в `db/queries/05.sql` и `06.sql`. Эндпоинты `GET /api/v1/analytics/*` выполняют его без изменений:

- `banned-players` — забаненные игроки и категории тикетов;
- `tournaments/above-average` — призовой выше среднего, `max_teams ≤ 8`;
- `teams/pending-applications` — pending-заявки по командам;
- `matches/outcomes` — расшифровка результата матчей;
- `judges/workload` — матрица «судья × категория»;
- `countries` — игроки по странам (баны, средний возраст);
- `teams/scores` — суммарный счёт команд > 10;
- `tickets/sla` — просроченные/закрытые тикеты;
- `overview` — сводные счётчики.

---

## 5. Аутентификация и безопасность

### 5.1. Пароли

- argon2id: `time_cost=3`, `memory_cost=65536` (64 MiB), `parallelism=4`, `hash_len=32`, `salt_len=16`.
- В БД хранится только хэш (`users.password_hash`), проверка — `PasswordHasher.verify`.
- Смена пароля (самим пользователем или админом) меняет хэш, а значит и `pwf`-фингерпринт → **все ранее выданные токены становятся недействительными**.

### 5.2. JWT

Claims access-токена:

```json
{
  "sub": "1",
  "jti": "uuid",
  "type": "access",
  "iat": 1730000000,
  "exp": 1730086400,
  "pwf": "16-символьный SHA-256 fingerprint password_hash"
}
```

- Подпись HS256, секрет `JWT_SECRET`.
- `type` различает `access`, `email_verify`, `password_reset`.
- Logout вставляет `jti` в `revoked_tokens`; `get_current_user` проверяет отзыв на каждом запросе.
- Истёкшие записи `revoked_tokens` удаляются при logout.
- Токены подтверждения email и сброса пароля — тоже JWT с ограниченным TTL; reset одноразовый, потому что после смены пароля меняется `pwf`.

### 5.3. Rate limiting входа

Перед проверкой пароля API считает неудачные попытки за окно `LOGIN_RATE_WINDOW_MINUTES` отдельно по логину и по IP:

```sql
SELECT COUNT(*) FILTER (WHERE lower(username) = lower(%s)) AS by_login,
       COUNT(*) FILTER (WHERE %s::inet IS NOT NULL AND ip_address = %s::inet) AS by_ip
FROM login_attempts
WHERE success = FALSE
  AND created_at > now() - (%s || ' minutes')::interval;
```

Запрос блокируется (`429 Too Many Requests`), если `by_login >= LOGIN_RATE_LIMIT` (по умолчанию 5)
**или** `by_ip >= LOGIN_RATE_LIMIT * 4` (20). Раздельные счётчики не позволяют одному IP
заблокировать все аккаунты после нескольких ошибок, но сохраняют защиту от перебора.
Заблокированная попытка пишется с `failure_reason='rate_limited'`. Все попытки (успешные и нет)
сохраняются в `login_attempts`; причины: `user_not_found`, `wrong_password`, `account_disabled`,
`email_not_verified`, `rate_limited`.

### 5.4. Email и сброс пароля

- При регистрации создаётся `email_verify`-токен; ссылка отправляется письмом.
- Если SMTP не настроен (`SMTP_HOST` пуст), письмо печатается в лог backend, а при `EXPOSE_TOKENS=true` токен возвращается в ответе API — удобно для демо.
- `POST /auth/forgot-password` не раскрывает существование аккаунта (всегда 202).
- `POST /auth/reset-password` проверяет `pwf` → после смены пароля повторно использовать токен нельзя.
- Вход без подтверждённого email блокируется при `REQUIRE_EMAIL_VERIFICATION=true`.

### 5.5. RBAC

Роли хранятся M2M в `user_roles`. Наследование:

```text
admin      → admin, organizer, judge, captain, player
organizer  → organizer, player
judge      → judge, player
captain    → captain, player
player     → player
```

Проверка — зависимость `require_roles(...)`; для команд дополнительно проверяется активное членство с ролью `captain`, для матчей — капитан одной из участвующих команд. Администратор проходит проверки организатора/судьи/капитана благодаря наследованию.

> RBAC проверяется на уровне API; БД дополнительно защищает инварианты (нельзя превысить лимит турнира, изменить audit_log, удалить последнего админа, иметь двойное членство и т.д.).

---

## 6. Карта эндпоинтов

Базовый префикс: `/api/v1`. Полные схемы запросов/ответов — в Swagger.

### Аутентификация

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| POST | `/auth/register` | public | регистрация + профиль игрока + письмо |
| POST | `/auth/login` | public | вход по username/email, rate limit |
| POST | `/auth/logout` | auth | отзыв `jti` |
| GET/POST | `/auth/verify-email` | public (токен) | подтверждение email |
| POST | `/auth/forgot-password` | public | запрос reset-токена |
| POST | `/auth/reset-password` | public (токен) | новый пароль |
| GET | `/auth/me` | auth | текущий пользователь |

### Пользователи и роли

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| GET | `/users` | admin | фильтры: role, is_active, status, search, даты; пагинация |
| POST | `/users` | admin | создание с ролями |
| GET | `/users/{id}` | admin | профиль |
| PATCH | `/users/{id}` | admin | email/username/статус/роли |
| DELETE | `/users/{id}` | admin | soft delete (`deleted_at`) |
| POST | `/users/{id}/block` | admin | блокировка |
| POST | `/users/{id}/unblock` | admin | разблокировка |
| POST | `/users/{id}/reset-password` | admin | сброс пароля |
| GET | `/users/{id}/roles` | admin | роли |
| POST | `/users/{id}/roles` | admin | назначить роль |
| DELETE | `/users/{id}/roles/{code}` | admin | снять роль |
| GET | `/roles` | public | справочник ролей |

### Игроки

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| GET | `/players` | public | поиск, страна, бан, команда |
| GET | `/players/me` | auth | свой профиль |
| GET | `/players/{id}` | public | карточка: команда, история, статистика |
| PATCH | `/players/{id}` | self/admin | ник, имя, страна, дата рождения |
| POST | `/players/{id}/ban` | judge/admin | бан через `sp_ban_player` |
| POST | `/players/{id}/unban` | judge/admin | разбан |

### Команды и заявки

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| GET | `/teams` | public | поиск по name/tag, включая расформированные |
| POST | `/teams` | player | создание, создатель → капитан |
| GET | `/teams/{id}` | public | состав + турниры |
| PATCH | `/teams/{id}` | captain/admin | название, тег, лого |
| DELETE | `/teams/{id}` | captain/admin | роспуск (`disbanded_at`) |
| GET | `/teams/{id}/members` | public | состав, `include_history` |
| POST | `/teams/{id}/leave` | player | выйти из команды |
| DELETE | `/teams/{id}/members/{player_id}` | captain/admin/self | кик/выход |
| PATCH | `/teams/{id}/members/{player_id}` | captain/admin | роль в составе |
| POST | `/teams/{id}/applications` | player | подать заявку |
| GET | `/teams/{id}/applications` | captain/admin | заявки команды |
| GET | `/applications/me` | auth | свои заявки |
| POST | `/applications/{id}/approve` | captain/admin | принять |
| POST | `/applications/{id}/reject` | captain/admin | отклонить |
| POST | `/applications/{id}/cancel` | author | отменить |

### Турниры

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| GET | `/tournaments` | public | фильтры status/format/q/даты |
| POST | `/tournaments` | organizer/admin | создание (`draft`) |
| GET | `/tournaments/{id}` | public | карточка + участники |
| PATCH | `/tournaments/{id}` | organizer/admin | редактирование |
| POST | `/tournaments/{id}/status` | organizer/admin | смена статуса с проверкой переходов |
| GET | `/tournaments/{id}/participants` | public | участники |
| POST | `/tournaments/{id}/register` | captain/admin | регистрация команды, лимит/баны |
| DELETE | `/tournaments/{id}/participants/{team_id}` | organizer/admin | снять команду |
| POST | `/tournaments/{id}/bracket` | organizer/admin | генерация сетки |
| GET | `/tournaments/{id}/bracket` | public | сетка по раундам |
| GET | `/tournaments/{id}/leaderboard` | public | таблица лидеров |

### Матчи

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| GET | `/matches` | public | tournament/status/team/даты |
| POST | `/matches` | organizer/admin | создать вручную |
| GET | `/matches/{id}` | public | матч + раунды |
| PATCH | `/matches/{id}` | organizer/admin | расписание, команды, best_of |
| POST | `/matches/{id}/start` | captain/admin | `scheduled → live` |
| POST | `/matches/{id}/games` | captain/admin | счёт раунда + пересчёт |
| POST | `/matches/{id}/submit` | captain/admin | `live → pending_review` |
| POST | `/matches/{id}/approve` | judge/admin | утвердить, победитель в следующий раунд |
| POST | `/matches/{id}/reject` | judge/admin | вернуть в `live` |
| POST | `/matches/{id}/cancel` | judge/organizer/admin | отмена с причиной |

### Тикеты

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| POST | `/tickets` | player+ | создать жалобу |
| GET | `/tickets` | judge/admin | фильтры status/category/priority/assignee/entity |
| GET | `/tickets/me` | auth | свои тикеты |
| GET | `/tickets/{id}` | judge/admin/author | тикет |
| POST | `/tickets/{id}/assign` | judge/admin | назначить судью |
| PATCH | `/tickets/{id}` | judge/admin | статус/приоритет/исполнитель |
| POST | `/tickets/{id}/resolve` | judge/admin | закрыть, опционально забанить игрока |
| POST | `/tickets/{id}/reject` | judge/admin | отклонить |

### Аудит и аналитика

| Метод | Путь | Доступ | Описание |
|---|---|---|---|
| GET | `/audit` | admin | фильтры user/action/entity/даты |
| GET | `/audit/actions` | admin | список действий |
| GET | `/login-attempts` | admin | попытки входа |
| GET | `/analytics/overview` | public | сводка |
| GET | `/analytics/banned-players` | judge/admin | SQL из `06.sql` |
| GET | `/analytics/tournaments/above-average` | public | SQL из `06.sql` |
| GET | `/analytics/teams/pending-applications` | organizer/admin | SQL из `06.sql` |
| GET | `/analytics/matches/outcomes` | public | SQL из `06.sql` |
| GET | `/analytics/judges/workload` | judge/admin | SQL из `06.sql` |
| GET | `/analytics/countries` | public | SQL из `06.sql` |
| GET | `/analytics/teams/scores` | public | SQL из `06.sql` |
| GET | `/analytics/tickets/sla` | judge/admin | SQL из `06.sql` |

Служебные: `GET /`, `GET /health`.

---

## 7. Соглашения API

- **Пагинация**: `limit` (1..200, по умолчанию 50) и `offset ≥ 0`; списки возвращают `{ "items": [...], "total": N, "limit": L, "offset": O }`.
- **Фильтры** — query-параметры с `pattern`-валидацией для enum-полей.
- **Даты** — ISO 8601 (`2025-04-01T10:00:00+03:00`).
- **Ошибки**:

```json
{
  "detail": "Нельзя оставить систему без администратора",
  "status": 409,
  "code": "last_admin"
}
```

Ошибки PostgreSQL транслируются: `unique_violation → 409`, `check_violation → 422`, `RAISE EXCEPTION` из процедур → `400 business_rule_violation`, `insufficient_privilege → 403`.
- **Аудит**: большинство изменяющих операций пишет запись в `audit_log` (старые/новые значения, IP, User-Agent). Часть процедур (`sp_assign_role`, `sp_cancel_match`, `sp_ban_player`) пишет аудит самостоятельно.

---

## 8. Сквозные сценарии

### 8.1. Регистрация и вход

```text
POST /auth/register → email_verify JWT (в письмо / в ответ в dev)
GET  /auth/verify-email?token=... → email_verified = true
POST /auth/login → access JWT
GET  /auth/me
```

### 8.2. Команда

```text
игрок: POST /teams                     → sp_create_team (капитан + роль captain)
игрок: POST /teams/{id}/applications   → sp_submit_application
капитан: GET /teams/{id}/applications
капитан: POST /applications/{id}/approve → sp_approve_application
капитан: PATCH /teams/{id}/members/{pid} → role=coach/player/captain
```

### 8.3. Турнир и матч

```text
организатор: POST /tournaments                         → draft
организатор: POST /tournaments/{id}/status {registration}
капитан:     POST /tournaments/{id}/register            → проверка max_teams + баны
организатор: POST /tournaments/{id}/bracket             → sp_generate_bracket
капитан:     POST /matches/{id}/start /games /submit    → pending_review
судья:       POST /matches/{id}/approve                 → sp_finish_match(_de)
             победитель автоматически попадает в next_match_id/next_slot
```

### 8.4. Жалоба и бан

```text
игрок:  POST /tickets {category, entity_type, entity_id}
судья:  GET /tickets?status=open
судья:  POST /tickets/{id}/assign
судья:  POST /tickets/{id}/resolve {resolution, ban_player=true}
        → sp_ban_player: players.is_banned=true + закрытие связанных тикетов
```

---

## 9. Соответствие требованиям

| Раздел `requirements.md` | Реализация |
|---|---|
| 1. Аутентификация | argon2id, JWT, verify email, reset, logout + `revoked_tokens`, rate limit, блокировка |
| 2. CRUD пользователей | `/users*`, soft delete, фильтры, сброс пароля |
| 3. Роли | `user_roles`, несколько ролей, наследование, API-RBAC |
| 4. Игрок | создание команды, заявки, выход, просмотр, тикеты |
| 5. Капитан | принятие/отклонение заявок, кик, роли состава, счёт матча |
| 6. Судья | тикеты, баны, approve/reject матчей, SLA-аналитика |
| 7. Организатор/админ | турниры, назначение судей через роли, пользователи, аудит |
| 8. Команды | профиль, заявки, состав, история `joined_at/left_at`, роспуск |
| 9. Турниры | CRUD, статусы, регистрация с лимитом, сетки, `next_match_id`, leaderboard |
| 10. Матчи | создание, расписание, `match_games`, `pending_review`, approve/reject, отмена |
| 11. Тикеты | категории, привязка к сущности, фильтры, назначение, статусы, бан |
| 12. Просмотр | публичные списки/карточки турниров, команд, игроков, матчей |
| 13. Аудит | `audit_log` (immutable), `login_attempts`, фильтры, JSONB before/after |

---

## 10. Разработка

Запуск с автоперезагрузкой:

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --reload
```

Добавление эндпоинта:

1. Опишите Pydantic-модели в `app/schemas.py`.
2. Добавьте функцию в соответствующий роутер, используя `connection()` и `fetch_one/fetch_all/execute/call_procedure`.
3. Проверьте права через `Depends(require_roles(...))` или helper.
4. Пишите аудит через `write_audit`.
5. Swagger обновится автоматически.

Правила SQL:

- только параметры `%s`, никакой конкатенации пользовательских значений;
- динамические `SET`/`WHERE` — только по белому списку полей;
- бизнес-инварианты лучше дублировать в БД (триггер/процедура);
- для многошаговых операций — одна транзакция (один `async with connection()`).

Проверка импортов и синтаксиса:

```bash
cd backend
python -m compileall -q app
python -c "import app.main"
```

---

## 11. Ограничения и идеи развития

- Access-токены живут 24 часа; refresh-токенов нет.
- Rate limit хранится в PostgreSQL; для высоких нагрузок уместнее Redis.
- SMTP-отправка минимальна; для production нужен нормальный почтовый сервис и шаблоны.
- Нет websocket/live-обновлений счёта.
- `login_attempts` не чистится автоматически — рекомендуется cron:
  `DELETE FROM login_attempts WHERE created_at < now() - interval '90 days';`
- Для production: сменить `JWT_SECRET` и пароли БД, выключить `EXPOSE_TOKENS`, сузить CORS, включить TLS, ограничить права роли БД (запретить UPDATE/DELETE `audit_log` на уровне грантов), добавить мониторинг и бэкапы.
- Автотестов нет; проверка — Swagger + `curl` из [`RUN.md`](RUN.md).
