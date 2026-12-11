# Thin wrappers around docker/up.sh (Podman/Docker detection lives there).
# Usage: make up | build | down | logs | ps | stub | gpu | help
# Dev:   make test | lint | fmt | typecheck | check

.PHONY: up build down logs ps stub gpu help test lint fmt typecheck check

UP := ./docker/up.sh

help:
	@$(UP) help

up:
	@$(UP) up

build:
	@$(UP) build

down:
	@$(UP) down

logs:
	@$(UP) logs

ps:
	@$(UP) ps

stub:
	@$(UP) stub

gpu:
	@$(UP) gpu

test:
	uv run pytest -q

lint:
	uv run ruff check
	uv run ruff format --check

fmt:
	uv run ruff check --fix
	uv run ruff format

typecheck:
	uv run mypy

check: lint typecheck test
