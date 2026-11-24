# The one command a change must pass before review, the same on a laptop and in CI.
# It needs Python 3, make, git and network for the first make toolchain; every other tool comes pinned from
# tools/toolchain/versions.json into a cache outside the checkout.

# Leave no bytecode in the checkout.
export PYTHONDONTWRITEBYTECODE = 1
PYTHON ?= python3
TOOLCHAIN := $(shell $(PYTHON) tools/toolchain/fetch.py --dir)
export PATH := $(TOOLCHAIN)/bin:$(PATH)
export PYTHONPATH := $(TOOLCHAIN)/python
export TF_PLUGIN_CACHE_DIR := $(dir $(TOOLCHAIN))plugins

.PHONY: toolchain pre-ci
toolchain:
	$(PYTHON) tools/toolchain/fetch.py

pre-ci: toolchain
	$(PYTHON) tools/guard/guard.py
	$(PYTHON) -m unittest discover -s tools/guard
	$(PYTHON) infra/cell/no_name_literals_test.py
	$(PYTHON) infra/zentrale/wurzel/keycloak_proxy_test.py
	$(PYTHON) infra/installationen/check.py
	$(PYTHON) infra/konten/check.py
