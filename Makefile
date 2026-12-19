.PHONY: setup test lint typecheck eval integration up down fmt

setup:
	pip install -e ".[dev,aws]"

lint:
	ruff check src tests && ruff format --check src tests

fmt:
	ruff format src tests && ruff check --fix src tests

typecheck:
	mypy

test:
	pytest --cov -m "not integration"

integration:
	pytest tests/integration -v

eval:
	RAG_ENV=test ragctl eval --suite eval

up:
	docker compose up --build -d

down:
	docker compose down
