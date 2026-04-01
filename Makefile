SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DELETE_ON_ERROR:
MAKEFLAGS += --warn-undefined-variables
MAKEFLAGS += --no-builtin-rules

.DEFAULT_GOAL := help
.PHONY: help
help: ## Display this message
	@grep -E \
		'^[a-zA-Z\.\$$/]+.*:.*?##\s.*$$' $(MAKEFILE_LIST) | \
		sort | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-38s\033[0m %s\n", $$1, $$2}'


PROJECT_NAME := miniagent
UV_RUN := uv run --frozen


.PHONY: gl
gl: ## Commit all and push to local repo
	git add .
	-git commit -m "Update"
	git push local main


.PHONY: p
p: ## Push to local repo
	git push local main

.PHONY: sync
sync: uv.lock ## Sync local dependencies
	uv sync

.PHONY: lock
lock: ## Lock the uv.lock file
	uv lock

.PHONY: lock-upgrade
lock-upgrade: ## Upgrade the uv.lock file
	uv lock --upgrade

.PHONY: lintcheck
lintcheck: ## Run lint checking using ruff
	$(UV_RUN) --all-extras ruff check .

.PHONY: typecheck-pyright
typecheck-pyright: ## Run type checking using pyright
	PYRIGHT_PYTHON_IGNORE_WARNINGS=1 $(UV_RUN) pyright

.PHONY: typecheck-mypy
typecheck-mypy: ## Run type checking using mypy
	$(UV_RUN) mypy .

.PHONY: typecheck-ty
typecheck-ty: ## Run type checking using ty
	$(UV_RUN) ty check

.PHONY: typecheck
typecheck: typecheck-pyright ## Run type checking with pyright

.PHONY: typecheck-all
typecheck-all: ## Run type checking with pyright, mypy, and ty
	-make -f $(MAKEFILE_LIST) typecheck-pyright
	-make -f $(MAKEFILE_LIST) typecheck-mypy
	-make -f $(MAKEFILE_LIST) typecheck-ty

.PHONY: check
check: lintcheck typecheck-all ## Run all checks

.PHONY: format
format: ## Format code using ruff
	$(UV_RUN) --all-extras ruff format .
	$(UV_RUN) --all-extras ruff check --fix .

.PHONY: fmt-lint
fmt-lint:
	make -f $(MAKEFILE_LIST) format
	$(UV_RUN) --all-extras ruff check --select I --fix
	make -f $(MAKEFILE_LIST) lintcheck


.PHONY: test
test:
	$(UV_RUN) --all-extras pytest tests



	
