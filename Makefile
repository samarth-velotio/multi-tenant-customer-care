MAKEFLAGS += --no-print-directory

.PHONY: setup db ollama smoke backend frontend test check check-fast lint-backend lint-frontend \
	types-backend types-frontend test-backend test-backend-fast test-frontend

# Install everything, create .env and turn on the git hook. Run once after cloning.
setup:
	cd backend && uv sync
	cd frontend/dashboard && npm ci
	@test -f .env || cp .env.example .env
	git config core.hooksPath .githooks

# Start Postgres, apply migrations and let the app's role log in.
db:
	docker compose up -d --wait
	cd backend && uv run alembic upgrade head && uv run python -m app.db.set_app_password

# Start Ollama with room for a whole prompt and reply. Its default is too small.
ollama:
	OLLAMA_CONTEXT_LENGTH=8192 ollama serve

# Check the model provider in .env with real calls. On OpenAI this costs money.
smoke:
	cd backend && uv run python -m app.llm.smoke

backend:
	cd backend && uv run uvicorn app.main:app --reload --reload-dir app --port 8000

frontend:
	cd frontend/dashboard && npm run dev

# These run in parallel, and keep going so every failure is reported.
test:
	@$(MAKE) -j2 -k test-backend test-frontend

check:
	@$(MAKE) -j6 -k lint-backend lint-frontend types-backend types-frontend test-backend test-frontend

# What the pre-commit hook runs: everything except tests that need the database.
check-fast:
	@$(MAKE) -j6 -k lint-backend lint-frontend types-backend types-frontend test-backend-fast test-frontend

lint-backend:
	cd backend && uv run ruff check . && uv run ruff format --check .

lint-frontend:
	cd frontend/dashboard && npm run --silent lint

types-backend:
	cd backend && uv run mypy

types-frontend:
	cd frontend/dashboard && npm run --silent typecheck

test-backend:
	cd backend && uv run pytest -q

test-backend-fast:
	cd backend && uv run pytest -q -m "not db"

test-frontend:
	cd frontend/dashboard && npm run --silent test
