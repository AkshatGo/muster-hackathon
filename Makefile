# Muster
#
# `make help` lists the targets. `make check` is what CI runs.

SHELL := /bin/bash
PY ?= .venv/bin/python
POSTGRES_URL ?= postgresql+asyncpg://muster:muster@localhost:5432/muster
COMPOSE := docker compose -f deploy/docker-compose.yml

.DEFAULT_GOAL := help
.PHONY: help install check lint types test test-all chaos postgres eval demo web screens \
        up down logs seed migrate schema verify image clean

help: ## list the targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## create the virtual environment and install everything
	uv venv
	uv pip install -e ".[dev,mcp]"

check: lint types test eval ## everything CI runs, in CI's order

lint: ## ruff check and format check
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

types: ## mypy --strict
	$(PY) -m mypy

test: ## the fast suites
	$(PY) -m pytest tests/unit tests/property tests/integration tests/tenancy \
		tests/drill_safety -q

test-all: ## every suite, including chaos
	$(PY) -m pytest -q

chaos: ## concurrency, crash recovery, the outbox
	$(PY) -m pytest tests/chaos -q -m chaos

postgres: ## the suites that need a real database (row-level security)
	$(COMPOSE) up -d postgres
	MUSTER_TEST_POSTGRES_URL=$(POSTGRES_URL) $(PY) -m pytest tests/tenancy -q

eval: ## attacks stopped against human decisions, and the release gates
	$(PY) -m muster.cli eval || $(PY) -c "import sys; sys.exit(1)"

demo: ## the specification's worked examples, end to end
	$(PY) -m muster.cli demo

web: ## build the demo screens (needs Node 22)
	cd web && npm ci && npm run build

screens: web ## build the demo screens and open them
	$(PY) -m muster.cli shield serve

up: ## the whole stack on a laptop
	$(COMPOSE) up --build -d
	@echo "console: http://localhost:8080/console"

down: ## stop the stack
	$(COMPOSE) down -v

logs: ## follow the api and worker logs
	$(COMPOSE) logs -f api worker

seed: ## create a demo workspace and print an API key
	$(COMPOSE) run --rm api seed

migrate: ## apply the migrations to POSTGRES_URL
	MUSTER_DATABASE_URL=$(POSTGRES_URL) $(PY) -m muster.cli migrate

schema: ## regenerate migrations/sql/0001_schema.sql from the models
	$(PY) -m scripts.gen_schema

verify: ## recompute every journal hash chain for a workspace
	@test -n "$(WORKSPACE)" || (echo "usage: make verify WORKSPACE=<id>" && exit 1)
	$(PY) -m muster.cli verify --workspace $(WORKSPACE)

image: ## build the container image
	docker build -f deploy/Dockerfile -t muster:local .

clean: ## remove caches and build output
	rm -rf .pytest_cache .mypy_cache .ruff_cache dist build .coverage coverage.xml
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
