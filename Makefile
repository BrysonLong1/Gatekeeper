# ---- Makefile ---------------------------------------------------------------

PY ?= python3
PIP ?= pip
VENVDIR ?= .venv
ACTIVATE = . $(VENVDIR)/bin/activate

APP ?= app:app
PORT ?= 8080

.PHONY: venv install run test lint fmt db-init clean

venv:
	@test -d $(VENVDIR) || $(PY) -m venv $(VENVDIR)
	@echo "✅ venv at $(VENVDIR)"

install: venv
	$(ACTIVATE); $(PIP) install --upgrade pip
	$(ACTIVATE); $(PIP) install -r requirements.txt
	@echo "✅ deps installed"

run:
	$(ACTIVATE); \
	export PORT=$(PORT); \
	gunicorn -k gthread -w 2 -b 0.0.0.0:$(PORT) $(APP)

test:
	$(ACTIVATE); pytest -q

lint:
	$(ACTIVATE); ruff check .

fmt:
	$(ACTIVATE); ruff check . --fix; black .; isort .

db-init:
	$(ACTIVATE); $(PY) -m migrate
	@echo "✅ migrations applied"

clean:
	rm -rf $(VENVDIR) .pytest_cache .ruff_cache **/__pycache__

