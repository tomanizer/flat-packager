.PHONY: lint format test coverage build dist-check release-check clean

test:  ## Run unit tests
	python3 -m unittest discover -s tests

coverage:  ## Run unit tests under coverage and report (fails below the floor)
	python3 -m coverage run -m unittest discover -s tests
	python3 -m coverage report

build:  ## Build wheel and sdist
	python3 -m build

dist-check: build  ## Validate built distributions with twine
	python3 -m twine check dist/*

release-check: test dist-check  ## Run release readiness checks

clean:  ## Remove build artifacts and caches
	rm -rf dist/ build/ *.egg-info src/*.egg-info .coverage .hypothesis/ .mypy_cache/ .pytest_cache/ .ruff_cache/
	find . -type d -name __pycache__ -not -path './.venv/*' -exec rm -rf {} +

lint:  ## Lint and format-check with ruff, type-check with mypy
	python3 -m ruff check src tests
	python3 -m ruff format --check src tests pack_repo.py unpack_repo.py
	python3 -m mypy

format:  ## Reformat code with ruff
	python3 -m ruff format src tests pack_repo.py unpack_repo.py
