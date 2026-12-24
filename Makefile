UV := $(shell command -v uv 2>/dev/null || echo $$HOME/.local/bin/uv)
DATABASE_URL ?= postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie
DATABASE_URL_TEST ?= postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie_test
DATASET_ARCHIVE_PATH ?= ./1797832421911-twiggy_genie_v1.zip
MLFLOW_PORT ?= 5000

.PHONY: db-up db-down migrate seed mlflow-up lint typecheck test check

db-up:
	docker compose up -d --wait

db-down:
	docker compose down

migrate:
	cd backend && DATABASE_URL="$(DATABASE_URL)" $(UV) run alembic upgrade head
	cd backend && DATABASE_URL="$(DATABASE_URL_TEST)" $(UV) run alembic upgrade head

seed:
	cd backend && $(UV) run python ../scripts/seed.py --archive "../$(DATASET_ARCHIVE_PATH)" --database-url "$(DATABASE_URL)"

mlflow-up:
	cd backend && $(UV) run mlflow server --host 127.0.0.1 --port $(MLFLOW_PORT) --backend-store-uri sqlite:///../mlflow.db --default-artifact-root ../mlartifacts

lint:
	cd backend && $(UV) run ruff check .

typecheck:
	cd backend && $(UV) run mypy app

test:
	cd backend && DATABASE_URL_TEST="$(DATABASE_URL_TEST)" $(UV) run pytest -v

check: lint typecheck test
