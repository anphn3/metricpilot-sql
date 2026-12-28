# The targets only wrap commands, so without make (Windows) you can run the lines below a target instead.
PY ?= $(firstword $(wildcard .venv/bin/python .venv/Scripts/python.exe) python)
.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck seed test test-postgres test-neural eval-compare eval-check eval-linking \
        eval-scaling api web web-check web-e2e assets up down

help:  ## List the targets
	@$(PY) -c "import re; [print(f'{n:14} {d}') for n, d in re.findall(r'^([a-z-]+):.*?## (.*)', open('Makefile').read(), re.M)]"

install:  ## Backend with test tools and the ONNX models' runtime, in the versions this was tested with
	$(PY) -m pip install -c constraints.txt -e ".[dev,neural]"

lint:  ## ruff: rules and formatting
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

format:  ## Apply ruff's fixes and formatting
	$(PY) -m ruff check --fix .
	$(PY) -m ruff format .

typecheck:  ## mypy --strict over src, evals and scripts
	$(PY) -m mypy

seed:  ## Build the legacy warehouse of both tenants (data/warehouse.duckdb)
	$(PY) -m scripts.seed_warehouses

test:  ## The whole offline suite: no Docker, no network, no key
	$(PY) -m pytest -n auto --maxprocesses 6

test-postgres:  ## The same guarantees on PostgreSQL 16 (docker compose up -d postgres)
	$(PY) -m pytest -m postgres -n auto --maxprocesses 4

test-neural:  ## Real ONNX embedder and cross-encoder (downloads about 150 MB once)
	$(PY) -m pytest -m neural

eval-compare:  ## 80 frozen questions, three arms and the red team; writes evals/reports/latest_benchmark.*
	$(PY) -m evals.run_eval --compare

eval-check:  ## Run the benchmark again and compare it with the committed report; writes nothing
	$(PY) -m evals.run_eval --check

eval-linking:  ## Schema linking with the real ONNX models; writes evals/reports/schema_linking_benchmark.*
	$(PY) -m evals.eval_schema_linking

eval-scaling:  ## What changes with 100 and 500 tables; writes evals/reports/scaling_benchmark.*
	$(PY) -m evals.scaling

api:  ## The API on http://localhost:8000
	$(PY) -m uvicorn metricpilot.api.app:create_app --factory --port 8000

web:  ## The dashboard on http://localhost:3000, as a production build
	cd web && npm ci && npm run build && npm start

web-check:  ## Types, unit tests and production build of the dashboard
	cd web && npm ci && npm run typecheck && npm test && npm run build

web-e2e:  ## The production build in a browser, on the real API (after web-check and seed)
	cd web && npx playwright install chromium && npm run e2e

assets:  ## Take the pictures and the walkthrough in docs/assets again (while api and web run; see web/scripts/assets.mjs)
	cd web && npm run assets
	$(PY) -m scripts.preview_gif

up:  ## Everything on PostgreSQL 16 in Docker
	docker compose up --build

down:  ## Stop it; the data stays in its volume
	docker compose down
