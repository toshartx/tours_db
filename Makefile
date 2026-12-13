.PHONY: help up down logs db reset dev install

help:
	@echo "make up      - собрать и запустить postgres + backend"
	@echo "make down    - остановить стек (данные сохраняются)"
	@echo "make reset   - удалить volume БД и пересоздать всё"
	@echo "make logs    - логи backend"
	@echo "make db      - запустить только PostgreSQL (docker compose в db/)"
	@echo "make install - установить зависимости backend локально"
	@echo "make dev     - запустить backend локально с autoreload"

up:
	docker compose up --build -d

down:
	docker compose down

reset:
	docker compose down -v --remove-orphans
	docker compose up --build -d

logs:
	docker compose logs -f backend

db:
	cd db && docker compose up -d

install:
	cd backend && python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt

dev:
	cd backend && . .venv/bin/activate && uvicorn app.main:app --reload --port 8000
