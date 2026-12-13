# Гайд по запуску

Проект состоит из двух частей:

- **БД** — PostgreSQL 16, схема/сиды/триггеры/процедуры лежат в `db/init/`;
- **backend** — FastAPI-приложение в `backend/`, работающее с БД **чистыми SQL-запросами** через `psycopg 3` (без ORM).

Swagger UI доступен по адресу **<http://localhost:8000/docs>**, ReDoc — <http://localhost:8000/redoc>, OpenAPI JSON — <http://localhost:8000/openapi.json>.
Статическая копия спецификации лежит в [`docs/openapi.json`](openapi.json) (обновляется командой `cd backend && python scripts/export_openapi.py ../docs/openapi.json`).

---

## 1. Требования

| Вариант | Что нужно |
|---|---|
| Docker (рекомендуется) | Docker Engine 24+ и Docker Compose v2 (`docker compose version`) |
| Локальный backend | Python 3.11+ (проверено на 3.14), PostgreSQL 16 (удобнее — в Docker) |

Свободные порты: `8000` (API), `5432` (PostgreSQL), `8080` (pgAdmin, опционально).

---

## 2. Быстрый старт: весь стек в Docker

Из корня репозитория:

```bash
docker compose up --build
```

Что произойдёт:

1. поднимется PostgreSQL (`esports-postgres`);
2. при первом старте выполнятся скрипты `db/init/01_schema.sql` → `05_api.sql` (схема, демо-данные, триггеры, процедуры, таблица отзыва токенов);
3. соберётся и запустится backend (`esports-backend`) на порту `8000`.

Проверка:

```bash
curl http://localhost:8000/health
# {"status":"ok","database":"up"}
```

Открыть Swagger: <http://localhost:8000/docs>.

Остановить:

```bash
docker compose down          # контейнеры остановятся, данные БД сохранятся в volume pgdata
docker compose down -v       # УДАЛИТЬ volume и пересоздать БД с нуля
```

> `docker compose down -v` удаляет все данные. Используйте его, если меняли `db/init/*.sql`:
> entrypoint-скрипты выполняются только при **пустом** volume.

### Демо-аккаунты

Пароль у всех: **`Password123!`**

| Логин | Роли | Комментарий |
|---|---|---|
| `admin` | admin | администратор |
| `pavel_org` | organizer | организатор турниров |
| `olga_judge` | judge | судья |
| `ivan_petrov` | player, captain | капитан Minsk Wolves |
| `dmitry_k` | player | капитан Grodno Falcons, игрок забанен |
| `sergey_m` | player | капитан Vitebsk Vipers |
| `alex_sidor` | player | игрок |
| `maria_k`, `nikita_v`, `artem_l` | player | игроки |

Быстрый вход через API:

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"login":"admin","password":"Password123!"}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

curl -s http://localhost:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN"
```

### pgAdmin (опционально)

```bash
docker compose --profile tools up -d
```

<http://localhost:8080>, логин `admin@email.com`, пароль `123456` (из `db/postgre.env`).
При подключении к серверу из pgAdmin укажите host `postgres`, port `5432`, user `db_user`, password `1111`, database `esports`.

---

## 3. Только база данных

Если backend запускается локально или вы хотите поработать с БД отдельно:

```bash
cd db
docker compose up -d
```

- PostgreSQL: `localhost:5432`, БД `esports`, пользователь `db_user`, пароль `1111`;
- pgAdmin: <http://localhost:8080> (`admin@email.com` / `123456`).

Остановка:

```bash
cd db
docker compose down       # данные сохраняются
docker compose down -v    # удалить данные
```

> Не запускайте одновременно `db/docker-compose.yaml` и корневой `docker-compose.yaml`:
> оба пробрасывают порт `5432`. Выберите один вариант.

---

## 4. Локальный запуск backend (без Docker)

1. Поднимите БД (см. раздел 3).
2. Создайте окружение и установите зависимости:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. Создайте `.env`:

```bash
cp .env.example .env
```

Значение по умолчанию `DATABASE_URL=postgresql://db_user:1111@localhost:5432/esports` подходит для БД из Docker.

4. Запустите:

```bash
uvicorn app.main:app --reload --port 8000
```

Swagger: <http://localhost:8000/docs>.

> Если backend запускается **внутри** docker-compose, host в `DATABASE_URL` должен быть `postgres`, а не `localhost` — это уже настроено в корневом `docker-compose.yaml`.

---

## 5. Переменные окружения

Все настройки — в `backend/.env` (шаблон: `backend/.env.example`). Основные:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `DATABASE_URL` | `postgresql://db_user:1111@localhost:5432/esports` | строка подключения |
| `JWT_SECRET` | `change-me...` | **обязательно заменить** в production |
| `ACCESS_TOKEN_TTL_MINUTES` | `1440` | время жизни access-токена |
| `EMAIL_TOKEN_TTL_MINUTES` | `1440` | время жизни токена подтверждения email |
| `RESET_TOKEN_TTL_MINUTES` | `30` | время жизни reset-токена |
| `LOGIN_RATE_LIMIT` | `5` | неудачных попыток по логину до 429 (по IP — в 4 раза больше) |
| `LOGIN_RATE_WINDOW_MINUTES` | `15` | окно rate limit |
| `EXPOSE_TOKENS` | `true` | возвращать токены подтверждения/сброса в ответе (только dev!) |
| `REQUIRE_EMAIL_VERIFICATION` | `true` | запрещать вход без подтверждённого email |
| `SMTP_HOST` и др. | пусто | при пустом `SMTP_HOST` письма пишутся в лог backend |
| `CORS_ORIGINS` | `*` | origins через запятую |

При первом запуске в Docker переменные задаются в `docker-compose.yaml`; для локального запуска — в `backend/.env`.

---

## 6. Порядок инициализации БД

Docker-образ PostgreSQL выполняет файлы из `db/init/` в алфавитном порядке:

| Файл | Содержимое |
|---|---|
| `01_schema.sql` | таблицы, индексы, внешние ключи |
| `02_seed.sql` | роли, пользователи, команды, турниры, матчи, тикеты, аудит |
| `03_triggers.sql` | триггеры целостности и защиты `audit_log` |
| `04_proc.sql` | хранимые процедуры (регистрация, команды, турниры, матчи, баны, сетки) |
| `05_api.sql` | таблица `revoked_tokens` для logout |

Если меняли любой из файлов:

```bash
docker compose down -v
docker compose up --build
```

Проверить, что всё применилось:

```bash
docker compose exec postgres psql -U db_user -d esports -c '\dt'
```

Альтернативный ручной прогон (если нужно применить скрипты без пересоздания volume) — выполните их по порядку внутри контейнера:

```bash
docker compose exec postgres bash -c '
  for f in /docker-entrypoint-initdb.d/*.sql; do
    echo "Applying $f";
    psql -v ON_ERROR_STOP=1 -U db_user -d esports -f "$f";
  done'
```

---

## 7. Проверка работы API

```bash
# 1. Health
curl -s http://localhost:8000/health

# 2. Регистрация (в dev вернётся email_verification_token)
curl -s -X POST http://localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"test@example.com","username":"test_user","password":"Password123!"}'

# 3. Подтверждение email токеном из ответа
curl -s "http://localhost:8000/api/v1/auth/verify-email?token=<TOKEN>"

# 4. Вход
curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"login":"test_user","password":"Password123!"}'
```

Публичные данные можно смотреть без токена:

```bash
curl -s 'http://localhost:8000/api/v1/tournaments?status=ongoing'
curl -s http://localhost:8000/api/v1/teams/1
curl -s http://localhost:8000/api/v1/matches/1
curl -s http://localhost:8000/api/v1/analytics/overview
```

Полный smoke-тест (стандартная библиотека Python, без зависимостей):

```bash
python3 backend/scripts/smoke_test.py
```

Скрипт проверяет health, вход админа и судьи, публичные карточки, регистрацию + подтверждение email, logout и отзыв токена.

Эндпоинты, требующие роли, удобнее проверять в Swagger: нажмите **Authorize** и вставьте `access_token` (без `Bearer `).

---

## 8. Типовые проблемы

| Симптом | Решение |
|---|---|
| `port is already allocated` на 5432 | уже запущен другой PostgreSQL/контейнер: `docker compose down` в `db/` или корне; либо смените порт |
| Backend падает с `Connection refused` | БД ещё не готова или неверный `DATABASE_URL`; в compose стоит healthcheck, подождите 5–10 с / смотрите `docker compose logs backend` |
| Изменения в `db/init/*.sql` не применяются | volume уже создан: `docker compose down -v` |
| `email_not_verified` при входе | подтвердите email токеном (dev) или используйте демо-аккаунты; либо поставьте `REQUIRE_EMAIL_VERIFICATION=false` |
| `401 Token revoked` | выполнен logout или сменился пароль — войдите заново |
| `401` после смены `JWT_SECRET` | старые токены подписаны другим ключом — войдите заново |
| `429 rate_limited` | 5 неудачных входов по одному логину (или 20 с одного IP) за 15 минут; подождите либо очистите `login_attempts` |
| Swagger не показывает кнопку Authorize | откройте `/docs`; схема `HTTPBearer` появляется автоматически |
| `docker compose` не видит `tools` | pgAdmin запускается только с `--profile tools` |
| Ошибки в init-скриптах | `docker compose logs postgres` — PostgreSQL останавливает инициализацию при первой ошибке |

Полный сброс окружения:

```bash
docker compose down -v --remove-orphans
docker compose up --build
```

---

## 9. Полезные команды

```bash
docker compose ps                       # статус
docker compose logs -f backend          # логи API
docker compose logs -f postgres         # логи БД
docker compose exec backend python -c "import app.main"   # проверка импорта
docker compose exec postgres psql -U db_user -d esports   # psql
docker compose exec postgres psql -U db_user -d esports -c "SELECT * FROM audit_log ORDER BY id DESC LIMIT 10;"
```

Makefile (из корня): `make up`, `make down`, `make logs`, `make db`, `make dev`, `make reset`.

Дальше: [гайд по проекту](PROJECT.md).
