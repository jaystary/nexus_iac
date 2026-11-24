# The one command a change must pass before review, the same on a laptop and in CI.
# Today it needs Python 3, make and git, and nothing else: the runner has no tofu, terragrunt or pip yet.
# Issue A0 pins the toolchain and adds tofu fmt and validate, the Terragrunt render and helm template here.

# Leave no bytecode in the checkout.
export PYTHONDONTWRITEBYTECODE = 1
PYTHON ?= python3

.PHONY: pre-ci
pre-ci:
	$(PYTHON) tools/guard/guard.py
	$(PYTHON) -m unittest discover -s tools/guard
	$(PYTHON) infra/cell/no_name_literals_test.py
	$(PYTHON) infra/zentrale/wurzel/keycloak_proxy_test.py
	$(PYTHON) infra/installationen/check.py
	$(PYTHON) infra/konten/check.py
