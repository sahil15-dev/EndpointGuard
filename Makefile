PYTHON ?= python

.PHONY: install lint type test demo
install:
	$(PYTHON) -m pip install -e ".[dev]"
lint:
	$(PYTHON) -m ruff check .
type:
	$(PYTHON) -m mypy
test:
	$(PYTHON) -m pytest --cov=endpointguard --cov-report=term-missing --cov-fail-under=85
demo:
	endpointguard demo --output-dir reports; test $$? -eq 1
