# The one command a change must pass before review, the same on a laptop and in CI, and the targets that roll an
# installation out and tear it down. It needs Python 3, make, git and network for the first make toolchain; every other
# tool comes pinned from tools/toolchain/versions.json into a cache outside the checkout.

# Leave no bytecode in the checkout.
export PYTHONDONTWRITEBYTECODE = 1
PYTHON ?= python3
TOOLCHAIN := $(shell $(PYTHON) tools/toolchain/fetch.py --dir)
CACHE := $(patsubst %/,%,$(dir $(TOOLCHAIN)))
export PATH := $(TOOLCHAIN)/bin:$(PATH)
export PYTHONPATH := $(TOOLCHAIN)/python
export TF_PLUGIN_CACHE_DIR := $(CACHE)/plugins
export INSTALLATION

# Every OpenTofu root: each directory with a .tf file.
ROOTS := $(patsubst %/,%,$(sort $(dir $(wildcard infra/*/*.tf infra/*/*/*.tf ledger/*/*.tf))))
# Roots that cannot validate yet, each with the package that makes it validate (root:package). This list only shrinks.
NOCH_NICHT_VALIDE :=
# The example installation the offline checks render and validate against.
BEISPIEL := nordwind
# Charts with their namespace; each renders with <chart>/ci/$(BEISPIEL)-values.yaml.
CHARTS := infra/host/chart:host infra/host/observability:observability infra/zentrale:zentrale
# At most this many units at once (proposal: all of them together time out starting their providers on a loaded machine).
PARALLELITAET ?= 4

.PHONY: toolchain pre-ci ausrollen-plan ausrollen abbauen-plan abbauen spiegel
toolchain:
	$(PYTHON) tools/toolchain/fetch.py
	mkdir -p "$(TF_PLUGIN_CACHE_DIR)"

pre-ci: toolchain
	$(PYTHON) tools/guard/guard.py
	$(PYTHON) -m unittest discover -s tools/guard
	$(PYTHON) infra/cell/no_name_literals_test.py
	$(PYTHON) infra/zentrale/wurzel/keycloak_proxy_test.py
	$(PYTHON) infra/installationen/check.py
	$(PYTHON) infra/konten/check.py
	$(PYTHON) tools/ausrollen/vergleich.py --check
	tofu fmt -check -recursive infra ledger
	@set -e; for r in $(filter-out $(foreach x,$(NOCH_NICHT_VALIDE),$(firstword $(subst :, ,$(x)))),$(ROOTS)); do \
	  echo "validate $$r"; \
	  export TF_DATA_DIR="$(CACHE)/data/$$(echo $$r | tr / _)"; \
	  tofu -chdir=$$r init -backend=false -input=false -lockfile=readonly -no-color >/dev/null; \
	  TF_WORKSPACE=$(BEISPIEL) tofu -chdir=$$r validate -no-color; \
	done
	@# The render reads every unit and root.hcl; a unit's kubectl read finds no cluster here and falls back by design.
	INSTALLATION=$(BEISPIEL) terragrunt render --all --json --non-interactive --no-tips >"$(CACHE)/render.json" 2>"$(CACHE)/render.log" \
	  || { cat "$(CACHE)/render.log"; exit 1; }
	@set -e; for c in $(CHARTS); do p=$${c%%:*}; n=$${c##*:}; \
	  helm lint --quiet --namespace $$n $$p -f $$p/ci/$(BEISPIEL)-values.yaml; \
	  helm template t --namespace $$n $$p -f $$p/ci/$(BEISPIEL)-values.yaml >/dev/null; \
	  echo "helm $$p: lint and template ok"; \
	done

# Each is one terragrunt run --all over every unit of the installation INSTALLATION.
TERRAGRUNT_ALLE = @test -n "$(INSTALLATION)" || { echo "usage: make $@ INSTALLATION=<installation>" >&2; exit 2; }; \
	terragrunt run --all --non-interactive --parallelism $(PARALLELITAET)
ausrollen-plan: toolchain
	$(TERRAGRUNT_ALLE) -- plan -lock=false

ausrollen: toolchain
	$(TERRAGRUNT_ALLE) -- apply

abbauen-plan: toolchain
	$(TERRAGRUNT_ALLE) -- plan -destroy -lock=false

abbauen: toolchain
	$(TERRAGRUNT_ALLE) -- destroy

# Copies the images of infra/spiegel/images.txt into the installation's ECR, after infra/cell is applied.
spiegel: toolchain
	@test -n "$(INSTALLATION)" || { echo "usage: make $@ INSTALLATION=<installation>" >&2; exit 2; }
	@set -eu; registry=$$(cd infra/cell && terragrunt output -raw registry); \
	  region=$$(sed -n 's/^  region: *//p' "infra/installationen/$(INSTALLATION).yaml"); \
	  infra/spiegel.sh "$$registry" "$$region"
