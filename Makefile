.PHONY: help setup dashboard paper crypto bench health test docker-up

SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

SYS_PYTHON := $(shell command -v python3 2>/dev/null || command -v python 2>/dev/null || echo python3)

help:
	@echo "PrismQuant Makefile targets:"
	@echo "  make setup      Create .venv and install editable package + pytest"
	@echo "  make dashboard  Start local web dashboard at http://127.0.0.1:8770/"
	@echo "  make paper      Run paper trading loop"
	@echo "  make crypto     Run 7x24 Crypto Alpha-X paper evolution daemon"
	@echo "  make bench      Run dual-kernel benchmark (PrismFlow + PrismPulse)"
	@echo "  make health     Run read-only system health check"
	@echo "  make test       Run pytest test suite"
	@echo "  make docker-up  Start containerized dashboard via Docker Compose"

setup:
	@if [ ! -d ".venv" ]; then "$(SYS_PYTHON)" -m venv .venv; fi
	@if [ -x ".venv/bin/python" ]; then \
		.venv/bin/python -m pip install --upgrade pip && \
		.venv/bin/python -m pip install -e . pytest; \
	elif [ -x ".venv/Scripts/python.exe" ]; then \
		.venv/Scripts/python.exe -m pip install --upgrade pip && \
		.venv/Scripts/python.exe -m pip install -e . pytest; \
	else \
		"$(SYS_PYTHON)" -m pip install --upgrade pip && \
		"$(SYS_PYTHON)" -m pip install -e . pytest; \
	fi

dashboard:
	bash ./scripts/prismquant.sh dashboard

paper:
	bash ./scripts/prismquant.sh paper

crypto:
	bash ./scripts/prismquant.sh crypto-paper

bench:
	bash ./scripts/prismquant.sh bench

health:
	bash ./scripts/prismquant.sh health

test:
	bash ./scripts/prismquant.sh test

docker-up:
	docker compose up -d prismquant-dashboard
