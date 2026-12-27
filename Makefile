# Developer shortcuts. Each service has its own virtualenv outside the repository.
#   make setup      create the virtualenvs and install dependencies
#   make lint       ruff on every service and the root tests and scripts
#   make typecheck  mypy (lenient baseline, see CONTRIBUTING.md)
#   make test       the three service suites and the root tests
#   make scan       scripts/scan.sh (set GERBANG_DENYLIST for your private denylist)
#   make check      lint, typecheck, test and the Markdown link check
SERVICES := bot gateway drive
VENVS ?= $(HOME)/.venvs/gerbang

.PHONY: setup lint typecheck test scan links check

setup:
	for s in $(SERVICES); do \
	  python3 -m venv $(VENVS)/$$s && \
	  $(VENVS)/$$s/bin/pip install -q -r services/$$s/requirements.txt -r services/$$s/requirements-dev.txt ruff mypy; \
	done
	python3 -m venv $(VENVS)/root
	$(VENVS)/root/bin/pip install -q -r requirements-dev.txt ruff

lint:
	for s in $(SERVICES); do (cd services/$$s && $(VENVS)/$$s/bin/ruff check .) || exit 1; done
	$(VENVS)/root/bin/ruff check scripts tests

typecheck:
	cd services/bot && $(VENVS)/bot/bin/mypy --config-file mypy.ini app
	cd services/gateway && $(VENVS)/gateway/bin/mypy --config-file mypy.ini gateway
	cd services/drive && $(VENVS)/drive/bin/mypy --config-file mypy.ini app

test:
	for s in $(SERVICES); do (cd services/$$s && $(VENVS)/$$s/bin/pytest -q .) || exit 1; done
	$(VENVS)/root/bin/pytest -q tests

scan:
	bash scripts/scan.sh

links:
	python3 scripts/check_links.py

check: lint typecheck test links
