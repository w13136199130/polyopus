PY ?= python
export PYTHONPATH := src

.PHONY: setup lint type imports schema test contracts check-contracts contracts-runtime doctor migrate check pg-up pg-down test-pg

PG_TEST_DSN ?= postgresql://postgres:postgres@127.0.0.1:55432/polyopus_test

setup:
	uv sync

lint:
	$(PY) -m ruff check src tests

type:
	$(PY) -m mypy src

imports:
	lint-imports

schema:
	$(PY) tools/extract_ddl.py --check
	$(PY) tools/generate_pg_migrations.py --check

errors:
	$(PY) tools/extract_errors.py --check

openapi-ts:
	$(PY) tools/generate_openapi_ts.py --check

test:
	$(PY) -m pytest

contracts:
	$(PY) -m contracts.generate

check-contracts:
	$(PY) -m contracts.check

contracts-runtime:
	PYTHONPATH=generated/py $(PY) -m contracts.runtime_check

doctor:
	$(PY) -m polyopus doctor

migrate:
	$(PY) -m polyopus migrate

pg-up:
	docker compose -f docker-compose.test.yml up -d --wait

pg-down:
	docker compose -f docker-compose.test.yml down -v

test-pg:
	POLY_TEST_PG_DSN="$(PG_TEST_DSN)" uv run --with "psycopg[binary]" $(PY) -m pytest tests/integration/test_pg_integration.py -q

check: lint type imports schema errors test check-contracts
	$(PY) contracts/coverage_check.py
