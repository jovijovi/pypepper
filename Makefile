APP_NAME:=pypepper
OS:=linux
PYTHON_VER:=3.13.18
IMAGE_TAG:=slim-trixie

PROJECT_DIR:=$(shell pwd -L)
GIT_BRANCH:=$(shell git -C "${PROJECT_DIR}" rev-parse --abbrev-ref HEAD | grep -v HEAD || git describe --tags || git -C "${PROJECT_DIR}" rev-parse --short HEAD)
GIT_COMMIT:=$(shell git rev-parse --short HEAD)
GIT_DIR:=$(shell pwd -L|xargs basename)
BUILD_DIR:=$(PROJECT_DIR)/dist
APP_DIR:=$(BUILD_DIR)
PYTHON_PATH=$(PROJECT_DIR)
DOCKER_DIR:=$(PROJECT_DIR)/docker
DOCKER_FILE=./docker/Dockerfile

ACTIVE_VENV=$(if $(and $(VIRTUAL_ENV),$(wildcard $(VIRTUAL_ENV)/bin/python)),$(patsubst %/,%,$(VIRTUAL_ENV)),$(if $(wildcard $(PROJECT_DIR)/.venv/bin/python),$(PROJECT_DIR)/.venv,))
BIN_PREFIX=$(if $(ACTIVE_VENV),$(ACTIVE_VENV)/bin/,)
PYTHON=$(if $(ACTIVE_VENV),$(ACTIVE_VENV)/bin/python,python3)

DOCKER_BRANCH:=$(shell printf '%s' "$(GIT_BRANCH)" | tr -cs 'A-Za-z0-9_.-' '-' | sed 's/^[.-]*//;s/[.-]*$$//')
VERSION=$(GIT_BRANCH).$(GIT_COMMIT)
COMMIT_TIME=$(shell git show -s --format=%cd $(GIT_COMMIT) --date=format:"%Y%m%d%H%M")
BUILD_TIME=$(shell date -u '+%Y%m%d%H%M')
APP_TAG=$(or $(DOCKER_BRANCH),head).$(GIT_COMMIT).$(BUILD_TIME)
VERSION_INFO='{"version":"$(VERSION)","gitCommit":"$(GIT_COMMIT)","commitTime":"$(COMMIT_TIME)","buildTime":"$(BUILD_TIME)","pythonVersion":"$(PYTHON_VER)"}'


.PHONY: build-prepare debug test build docker clean publish-test publish help check lint docs docs-serve audit

all: test clean docker

build-prepare: clean
	@echo "[BUILD] Prepare for building..."
	mkdir -p $(APP_DIR)
	uv sync --locked --all-extras --dev

lint:
	@echo "[BUILD] Running ruff and mypy..."
	"$(BIN_PREFIX)ruff" check pypepper scripts example tests
	"$(BIN_PREFIX)ruff" format --check pypepper scripts example tests
	"$(BIN_PREFIX)mypy" pypepper
	"$(BIN_PREFIX)mypy" --explicit-package-bases scripts example

docs:
	@echo "[BUILD] Building documentation..."
	"$(BIN_PREFIX)mkdocs" build --strict

docs-serve:
	@echo "[BUILD] Serving documentation..."
	"$(BIN_PREFIX)mkdocs" serve

audit:
	@echo "[BUILD] Auditing locked uv.lock dependency graph..."
	"$(PYTHON)" ./scripts/pip_audit.py

check: lint
	@echo "[BUILD] Checking mutable class attributes..."
	"$(PYTHON)" ./scripts/check_mutable_class_attrs.py

test: clean check
	@echo "[BUILD] Testing"
	"$(BIN_PREFIX)pytest" --cov=pypepper --cov-report=xml:coverage.xml --cov-report=term --cov-fail-under=90 tests/

build: build-prepare
	@echo "[BUILD] Building binary"
	"$(PYTHON)" ./scripts/build.py
	@echo $(VERSION_INFO) > $(APP_DIR)/git.json

docker:
	@echo "[BUILD] Building docker image..."
	@printf '%s\n' $(VERSION_INFO) > $(PROJECT_DIR)/git.json
	@rc=0; docker buildx build \
	  --pull \
	  --load \
	  --force-rm \
	  -f $(DOCKER_FILE) \
	  -t $(APP_NAME):$(APP_TAG) . || rc=$$?; \
	  rm -f $(PROJECT_DIR)/git.json; \
	  exit $$rc
	docker tag $(APP_NAME):$(APP_TAG) $(APP_NAME):latest
	docker images --filter "reference=$(APP_NAME)"
	@echo "[BUILD] The Docker image has been built."

clean:
	@echo "[BUILD] Cleaning..."
	rm -rf ./dist/ ./site/
	rm -f ./git.json ./coverage.xml
	rm -rf .pytest_cache .coverage
	@echo "[BUILD] Cleaned"

publish-test: clean
	"$(PYTHON)" -m build
	"$(PYTHON)" -m twine check --strict dist/*
	"$(PYTHON)" -m twine upload --verbose --repository testpypi dist/*

publish: clean
	"$(PYTHON)" -m build
	"$(PYTHON)" -m twine check --strict dist/*
	"$(PYTHON)" -m twine upload --repository pypi dist/*

help:
	@cat ./docs/makefile/help.txt
