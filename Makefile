.PHONY: check typecheck resolve

PYTHON = .venv/bin/python

# Check everything — same rules as CI, all at once
check:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m mypy . --ignore-missing-imports --no-error-summary
	$(PYTHON) -m pytest --cov=. --cov-report=term-missing --cov-fail-under=70

# Type check only
typecheck:
	$(PYTHON) -m mypy . --ignore-missing-imports --no-error-summary

# Auto-fix what can be fixed
resolve:
	$(PYTHON) -m ruff check . --fix
	$(PYTHON) -m ruff format .
