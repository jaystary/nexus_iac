# The one command a change must pass before review, the same on a laptop and in CI, and the targets that roll an
# installation out and tear it down. It needs Python 3 (and Python 3.12 or 3.13 for the ledger fixture tests in pre-ci),
# make, git and network for the first make toolchain; every other tool comes pinned from tools/toolchain/versions.json
# into a cache outside the checkout.

# Leave no bytecode in the checkout.
export PYTHONDONTWRITEBYTECODE = 1
PYTHON ?= python3
TOOLCHAIN := $(shell $(PYTHON) tools/toolchain/fetch.py --dir)
$(if $(TOOLCHAIN),,$(error tools/toolchain/fetch.py --dir printed no directory))
CACHE := $(patsubst %/,%,$(dir $(TOOLCHAIN)))
export PATH := $(TOOLCHAIN)/bin:$(PATH)
export PYTHONPATH := $(TOOLCHAIN)/python
export TF_PLUGIN_CACHE_DIR := $(CACHE)/plugins
export INSTALLATION

# Every OpenTofu root and module: each directory with a .tf file in Git, at any depth.
ROOTS := $(patsubst %/,%,$(sort $(dir $(shell git ls-files --cached --others --exclude-standard '*.tf'))))
# What pre-ci writes per checkout (data directories, render output): ignored by Git, removed by git clean. Only the
# downloads, the toolchain and the provider plugin cache are shared between checkouts.
WORK := $(CURDIR)/.pre-ci
# Roots that cannot validate yet, each with the package that makes it validate (root:package). This list only shrinks.
NOCH_NICHT_VALIDE :=
# The example installation the offline checks render and validate against.
BEISPIEL := nordwind
# Charts with their namespace; each renders with <chart>/ci/$(BEISPIEL)-values.yaml, the observability chart with the
# values the host chart passes it. pre-ci fails on a Chart.yaml not listed.
CHARTS := infra/host/chart:host infra/host/observability:observability infra/zentrale:zentrale infra/cell-addons/objects:argocd infra/witness/chart:witness
# The host chart reads the installation manifest as its values, with what infra/cell-addons computes beside it.
HOST_VALUES := -f infra/installationen/$(BEISPIEL).yaml -f infra/host/chart/ci/$(BEISPIEL)-values.yaml
HOST_GOLDEN := infra/host/chart/ci/$(BEISPIEL)-golden.yaml
# Ledger fixture venv shared by lock+interpreter hash; dbt-core 1.11.16 supports Python <=3.13 (needs 3.12 or 3.13).
LEDGER_PYTHON ?= $(shell for p in python3.13 python3.12 /usr/bin/python3 $(PYTHON); do \
  if command -v "$$p" >/dev/null 2>&1 && "$$p" -c 'import sys; sys.exit(0 if (3,12) <= sys.version_info[:2] <= (3,13) else 1)' 2>/dev/null; then \
    printf '%s' "$$p"; break; \
  fi; done)
LEDGER_PYTHON := $(LEDGER_PYTHON)
LEDGER_VENV := $(CACHE)/ledger-$(shell { cat ledger/requirements-test.txt; if [ -n "$(LEDGER_PYTHON)" ] && command -v "$(LEDGER_PYTHON)" >/dev/null 2>&1; then "$(LEDGER_PYTHON)" -VV; else echo missing; fi; } | $(PYTHON) -c "import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()[:16])")
HOST_CORE_VALUES := $(HOST_VALUES) -f infra/host/chart/ci/core-values.yaml
HOST_CORE_GOLDEN := infra/host/chart/ci/core-golden.yaml
# A second invented installation over the example: other names, an end, a value of the running installation missing.
HOST_SECOND := infra/host/chart/ci/second-values.yaml
# At most this many units at once (proposal: all of them together time out starting their providers on a loaded machine).
PARALLELITAET ?= 4

.PHONY: toolchain pre-ci host-golden installation-diff ausrollen-plan ausrollen abbauen-plan abbauen spiegel
toolchain:
	$(PYTHON) tools/toolchain/fetch.py
	mkdir -p "$(TF_PLUGIN_CACHE_DIR)"

# The key is the lock's hash, so an existing directory is the right one. Each build goes to its own directory and only a
# complete one is renamed into place: rename(2) never moves into an existing directory, and a checkout that loses the
# race to another drops its copy. pip comes from the toolchain (PYTHONPATH).
$(LEDGER_VENV): | toolchain
	@set -e; \
	  if [ -z "$(LEDGER_PYTHON)" ] || ! command -v "$(LEDGER_PYTHON)" >/dev/null 2>&1 || ! "$(LEDGER_PYTHON)" -c 'import sys; sys.exit(0 if (3,12) <= sys.version_info[:2] <= (3,13) else 1)' 2>/dev/null; then \
	    echo "error: ledger fixture tests require Python 3.12 or 3.13 (dbt-core 1.11.16 supports Python <=3.13); set LEDGER_PYTHON" >&2; \
	    exit 1; \
	  fi; \
	  tmp=$$(mktemp -d "$@.XXXXXX"); trap 'rm -rf "$$tmp"' EXIT; \
	  "$(LEDGER_PYTHON)" -m venv --without-pip "$$tmp"; \
	  "$$tmp/bin/python" -m pip install --quiet --disable-pip-version-check --no-deps --require-hashes --only-binary :all: \
	    -r ledger/requirements-test.txt; \
	  $(PYTHON) -c 'import os, sys; os.rename(sys.argv[1], sys.argv[2])' "$$tmp" "$@" 2>/dev/null || test -x "$@/bin/python"

pre-ci: toolchain $(LEDGER_VENV)
	$(PYTHON) tools/guard/guard.py
	$(PYTHON) -m unittest discover -s tools/guard
	$(PYTHON) infra/cell/no_name_literals_test.py
	$(PYTHON) infra/cell/karpenter_policy_test.py
	$(PYTHON) infra/cell/spiegel_policy_test.py
	$(PYTHON) infra/cell/steuerung_taint_test.py
	$(PYTHON) infra/zentrale/wurzel/keycloak_proxy_test.py
	$(PYTHON) infra/zentrale/wurzel/kern_db_wait_test.py
	$(PYTHON) infra/zentrale/keycloak/wait_ready_test.py
	$(PYTHON) infra/zentrale/render_test.py
	$(PYTHON) infra/zentrale/login_theme_test.py
	$(PYTHON) infra/forgejo-bau/schicht_test.py
	$(PYTHON) infra/external-secrets/access_check_test.py
	$(PYTHON) infra/installationen/check.py
	$(PYTHON) infra/konten/check.py
	$(PYTHON) infra/installationen/check_test.py
	$(PYTHON) infra/installationen/schlaf_test.py
	$(PYTHON) infra/installation/check.py
	$(PYTHON) infra/konten/vorhanden_test.py
	$(PYTHON) infra/konten/check_test.py
	$(PYTHON) infra/helm_registry_test.py
	$(PYTHON) infra/spire/aws/destroy_exclude_test.py
	$(PYTHON) infra/datenbank/destroy_exclude_test.py
	$(PYTHON) infra/datenbank/store2_dek_shredding_test.py
	$(PYTHON) infra/datenbank/bootstrap_enterprise_test.py
	$(PYTHON) infra/datenbank/bootstrap_rule_store_test.py
	$(PYTHON) infra/witness/check.py
	$(PYTHON) infra/witness/witness_test.py
	$(PYTHON) tools/ausrollen/vergleich.py --check
	$(PYTHON) tools/ausrollen/person_check.py --selftest
	$(PYTHON) tools/ausrollen/person_check_test.py
	$(PYTHON) tools/ausrollen/stage_enterprise_bundles_test.py
	$(PYTHON) tools/ausrollen/reset_nonprod_cell_test.py
	$(PYTHON) tools/ausrollen/runbook_test.py
	$(PYTHON) tools/toolchain/fetch_test.py
	$(PYTHON) infra/host/observability/render_test.py
	$(PYTHON) tools/ausrollen/otelcol_validate_test.py
	$(PYTHON) infra/spiegel/age.py infra/spiegel/images.txt >/dev/null
	$(PYTHON) infra/spiegel/age_test.py
	$(PYTHON) infra/spiegel/consumers_test.py
	$(PYTHON) ledger/privacy_policy_test.py
	$(PYTHON) ledger/publish_test.py
	$(PYTHON) ledger/api_server_test.py
	$(LEDGER_VENV)/bin/python ledger/sql_test.py
	tofu fmt -check -recursive $(ROOTS)
	@set -e; for r in $(filter-out $(foreach x,$(NOCH_NICHT_VALIDE),$(firstword $(subst :, ,$(x)))),$(ROOTS)); do \
	  echo "validate $$r"; \
	  export TF_DATA_DIR="$(WORK)/data/$$(echo $$r | tr / _)"; \
	  tofu -chdir=$$r init -backend=false -input=false -lockfile=readonly -no-color >/dev/null; \
	  TF_WORKSPACE=$(BEISPIEL) tofu -chdir=$$r validate -no-color; \
	  if ls $$r/*.tftest.hcl >/dev/null 2>&1; then tofu -chdir=$$r test -no-color; fi; \
	done
	@# Every root with a backend is a Terragrunt unit, and Terragrunt finds exactly those units.
	@want=$$(for r in $(ROOTS); do grep -lq 'backend "s3"' $$r/*.tf && echo $$r; done | sort); \
	  got=$$(terragrunt find --no-tips | sort); \
	  [ "$$want" = "$$got" ] || { echo "roots with a backend: $$want"; echo "units Terragrunt finds: $$got"; exit 1; }
	@# The render reads every unit and root.hcl offline: no kubeconfig, so a unit's kubectl read fails closed to its fallback.
	@mkdir -p "$(WORK)"
	KUBECONFIG=/dev/null INSTALLATION=$(BEISPIEL) terragrunt render --all --json --non-interactive --no-tips >"$(WORK)/render.json" 2>"$(WORK)/render.log" \
	  || { cat "$(WORK)/render.log"; exit 1; }
	$(PYTHON) tools/ausrollen/schluessel_test.py
	@set -e; for f in $$(git ls-files --cached --others --exclude-standard '*Chart.yaml'); do d=$${f%/Chart.yaml}; \
	  case " $(CHARTS) " in *" $$d:"*) ;; *) echo "$$d is not in CHARTS of the Makefile"; exit 1;; esac; done
	@# The observability chart takes the values the host chart's Application passes it, so a renamed key shows here.
	helm template host --namespace argocd infra/host/chart $(HOST_VALUES) \
	  | $(PYTHON) tools/ausrollen/valuesobject.py observability >"$(WORK)/infra_host_observability.yaml"
	@set -e; for c in $(CHARTS); do p=$${c%%:*}; n=$${c##*:}; \
	  v=$$p/ci/$(BEISPIEL)-values.yaml; [ -f $$v ] || v="$(WORK)/$$(echo $$p | tr / _).yaml"; \
	  v="-f $$v"; [ $$p != infra/host/chart ] || v="$(HOST_VALUES)"; \
	  helm lint --quiet --namespace $$n $$p $$v; \
	  helm template t --namespace $$n $$p $$v >/dev/null; \
	  echo "helm $$p: lint and template ok"; \
	done
	@# Generator drift: a changed template or example input without the new render fails here (both standalone and spec.core).
	@helm template host --namespace argocd infra/host/chart $(HOST_VALUES) | diff -q $(HOST_GOLDEN) - >/dev/null \
	  || { echo "$(HOST_GOLDEN) differs from the render of infra/host/chart; if the change is meant, run make host-golden" >&2; exit 1; }
	@echo "$(HOST_GOLDEN): equals the render"
	@helm template host --namespace argocd infra/host/chart $(HOST_CORE_VALUES) | diff -q $(HOST_CORE_GOLDEN) - >/dev/null \
	  || { echo "$(HOST_CORE_GOLDEN) differs from the core render of infra/host/chart; if the change is meant, run make host-golden" >&2; exit 1; }
	@echo "$(HOST_CORE_GOLDEN): equals the render"
	@$(PYTHON) tools/ausrollen/valuesobject.py observability <$(HOST_CORE_GOLDEN) >"$(WORK)/core-observability-values.yaml"
	@helm lint --quiet --namespace observability infra/host/observability -f "$(WORK)/core-observability-values.yaml"
	@helm template t --namespace observability infra/host/observability -f "$(WORK)/core-observability-values.yaml" >"$(WORK)/core-observability.yaml"
	@helm template host --namespace argocd infra/host/chart $(HOST_VALUES) -f $(HOST_SECOND) >"$(WORK)/second.yaml"
	@! grep -n $(BEISPIEL) "$(WORK)/second.yaml" || { echo "the render of $(HOST_SECOND) names the example $(BEISPIEL)" >&2; exit 1; }
	@$(PYTHON) tools/ausrollen/valuesobject.py observability <"$(WORK)/second.yaml" >"$(WORK)/second-observability-values.yaml"
	@helm lint --quiet --namespace observability infra/host/observability -f "$(WORK)/second-observability-values.yaml"
	@helm template t --namespace observability infra/host/observability -f "$(WORK)/second-observability-values.yaml" >"$(WORK)/second-observability.yaml"
	@! grep -n $(BEISPIEL) "$(WORK)/second-observability.yaml" || { echo "the observability render of $(HOST_SECOND) names the example $(BEISPIEL)" >&2; exit 1; }
	@# The charts the Applications of the host chart install, rendered with the values they pass (chart archives are cached
	@# by digest); rights, images and the CoreDNS rule are held to these renders, not to the values.
	@rm -rf "$(WORK)/children"
	CHART_CACHE="$(CACHE)/charts" $(PYTHON) tools/ausrollen/children.py $(HOST_GOLDEN) "$(WORK)/children" infra/installationen/$(BEISPIEL).yaml
	$(PYTHON) tools/ausrollen/render_check.py infra/host/chart/ci/$(BEISPIEL)-values.yaml $(HOST_GOLDEN) $(HOST_CORE_GOLDEN) "$(WORK)/core-observability.yaml" "$(WORK)"/children/*.yaml infra/cell-addons/probe/*.yaml
	$(PYTHON) tools/ausrollen/render_check.py $(HOST_SECOND) "$(WORK)/second.yaml" "$(WORK)/second-observability.yaml"
	@# The Zentrale's release (standalone and coreEnabled) is held to the same rules; its images live in the installation's registry under a path too.
	helm template zentrale --namespace zentrale infra/zentrale -f infra/zentrale/ci/$(BEISPIEL)-values.yaml >"$(WORK)/zentrale.yaml"
	helm template zentrale --namespace zentrale infra/zentrale -f infra/zentrale/ci/$(BEISPIEL)-values.yaml \
	  --set coreEnabled=true --set-file datenbank.kernRollenSQL=infra/datenbank/bootstrap-kern.sql \
	  --set datenbank.kernSecretPraefix=fabrik/werk/$(BEISPIEL)/core >"$(WORK)/zentrale-core.yaml"
	helm template zentrale --namespace zentrale infra/zentrale -f infra/zentrale/ci/$(BEISPIEL)-values.yaml \
	  --set coreEnabled=true --set-file datenbank.kernRollenSQL=infra/datenbank/bootstrap-kern.sql \
	  --set datenbank.kernSecretPraefix=fabrik/werk/$(BEISPIEL)/core \
	  --set enterpriseDbEnabled=true --set-file datenbank.enterpriseRollenSQL=infra/datenbank/bootstrap-enterprise.sql \
	  --set datenbank.enterpriseSecretPraefix=fabrik/werk/$(BEISPIEL)/adapter-enterprise-store >"$(WORK)/zentrale-enterprise.yaml"
	helm template zentrale --namespace zentrale infra/zentrale -f infra/zentrale/ci/$(BEISPIEL)-values.yaml \
	  --set coreEnabled=true --set-file datenbank.kernRollenSQL=infra/datenbank/bootstrap-kern.sql \
	  --set datenbank.kernSecretPraefix=fabrik/werk/$(BEISPIEL)/core \
	  --set ruleStoreDbEnabled=true --set-file datenbank.ruleStoreRollenSQL=infra/datenbank/bootstrap-rule-store.sql \
	  --set datenbank.ruleStoreSecretPraefix=fabrik/werk/$(BEISPIEL)/rule-store >"$(WORK)/zentrale-rule-store.yaml"
	$(PYTHON) tools/ausrollen/render_check.py infra/host/chart/ci/$(BEISPIEL)-values.yaml "$(WORK)/zentrale.yaml" "$(WORK)/zentrale-core.yaml" "$(WORK)/zentrale-enterprise.yaml" "$(WORK)/zentrale-rule-store.yaml"
	@# Every line of the mirror list has a consumer, and every mirror reference of the tree and the renders is a line of it.
	@# The Zentrale renders once more with the Forgejo admin Job, which the example input leaves out; any CIDR renders it.
	helm template zentrale --namespace zentrale infra/zentrale -f infra/zentrale/ci/$(BEISPIEL)-values.yaml \
	  --set forgejoAdmin.enabled=true --set forgejoAdmin.netzCIDR=10.0.0.0/16 >"$(WORK)/zentrale-admin.yaml"
	$(PYTHON) infra/spiegel/consumers.py infra/spiegel/images.txt $(HOST_GOLDEN) $(HOST_CORE_GOLDEN) "$(WORK)/core-observability.yaml" "$(WORK)"/children/*.yaml "$(WORK)/zentrale-admin.yaml" "$(WORK)/zentrale-core.yaml" "$(WORK)/zentrale-enterprise.yaml" "$(WORK)/zentrale-rule-store.yaml" \
	  "$(WORK)/second.yaml" "$(WORK)/second-observability.yaml"
	$(PYTHON) infra/external-secrets/access_check.py $(BEISPIEL) $(HOST_GOLDEN) "$(WORK)/zentrale.yaml"
	$(PYTHON) infra/host/chart/ci/core_test.py
	$(PYTHON) infra/host/chart/ci/connect_test.py
	$(PYTHON) infra/host/chart/ci/apps_login_contract_test.py
	$(PYTHON) infra/host/chart/ci/mcp_entry_test.py
	$(PYTHON) infra/host/chart/ci/edge_estimator_contract_test.py
	$(PYTHON) infra/host/chart/ci/basis_test.py "$(WORK)"/children/*.yaml "$(WORK)/core-observability.yaml"
	$(PYTHON) infra/host/chart/ci/kata_test.py
	$(PYTHON) infra/cell-addons/declaration_url_test.py
	$(PYTHON) infra/cell-addons/helm_template_plan_test.py
	$(PYTHON) infra/cell-addons/karpenter_drain_test.py
	$(PYTHON) infra/forgejo-sicherung/destroy_rerun_test.py
	$(PYTHON) infra/cell-addons/rechte_test.py "$(WORK)/core-observability.yaml" "$(WORK)"/children/*.yaml
	$(PYTHON) tools/ausrollen/otelcol_validate.py $(HOST_GOLDEN) $(HOST_CORE_GOLDEN) "$(WORK)/children/observability.yaml" "$(WORK)/core-observability.yaml" "$(WORK)/second.yaml" "$(WORK)/second-observability.yaml"

# Rewrites the committed renders after an intended change of the host chart or of the example inputs.
host-golden: toolchain
	helm template host --namespace argocd infra/host/chart $(HOST_VALUES) > $(HOST_GOLDEN)
	helm template host --namespace argocd infra/host/chart $(HOST_CORE_VALUES) > $(HOST_CORE_GOLDEN)

# Compare a fresh render of infra/installation's inputs against origin/main:installation.yaml of the declaration
# repository clone (defaults to .artifacts/ausrollen/<installation>/deklaration; optional override DECL_REPO=<path>).
# Read-only; prints unified diff and exits 1 when they differ.
installation-diff: toolchain
	@test -n "$(INSTALLATION)" || { echo "usage: make installation-diff INSTALLATION=<installation> [DECL_REPO=<path>]" >&2; exit 2; }
	@set -eu; \
	  decl="$(if $(DECL_REPO),$(DECL_REPO),.artifacts/ausrollen/$(INSTALLATION)/deklaration)"; \
	  test -d "$$decl/.git" || { echo "installation-diff: missing declaration repository clone at $$decl (clone it in A6.3 or pass DECL_REPO=<path>)" >&2; exit 2; }; \
	  meta=$$($(PYTHON) -c 'import sys; sys.path.insert(0, "infra/installationen"); import check; s = check.parse_yaml(open(sys.argv[1]).read())["spec"]; print(s["region"], s["factory"], s["git"]["declarationRepo"])' "infra/installationen/$(INSTALLATION).yaml"); \
	  set -- $$meta; region="$$1"; factory="$$2"; decl_repo="$$3"; \
	  origin=$$(git -C "$$decl" remote get-url origin); \
	  case "$$origin" in *"/$${decl_repo}.git"|*"/$${decl_repo}") ;; *) echo "installation-diff: $$decl origin ($$origin) does not match spec.git.declarationRepo ($$decl_repo)" >&2; exit 2 ;; esac; \
	  tmp=$$(mktemp -d); pf_pid=; cleanup() { [ -n "$$pf_pid" ] && kill "$$pf_pid" 2>/dev/null || true; rm -rf "$$tmp"; }; trap cleanup EXIT; \
	  INSTALLATION_DIFF=1 INSTALLATION="$(INSTALLATION)" terragrunt run --working-dir infra/installation --non-interactive --tf-forward-stdout --log-level error --no-tips -- plan -lock=false -out="$$tmp/plan" -no-color >"$$tmp/plan.out" \
	    || { rc=$$?; cat "$$tmp/plan.out" >&2; exit $$rc; }; \
	  INSTALLATION_DIFF=1 INSTALLATION="$(INSTALLATION)" terragrunt run --working-dir infra/installation --non-interactive --tf-forward-stdout --log-level error --no-tips -- show -json "$$tmp/plan" >"$$tmp/plan.json" \
	    || { rc=$$?; cat "$$tmp/plan.json" >&2; exit $$rc; }; \
	  $(PYTHON) -c 'import json, sys; sys.stdout.write(json.load(sys.stdin)["planned_values"]["outputs"]["installation_yaml"]["value"])' <"$$tmp/plan.json" >"$$tmp/rendered.yaml"; \
	  case "$$origin" in \
	    https://forgejo.zentrale.svc.cluster.local:8444/*) \
	      kubectl --context "$(INSTALLATION)" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' >"$$tmp/ca.b64"; \
	      base64 -d <"$$tmp/ca.b64" >"$$tmp/ca.crt"; \
	      if ! $(PYTHON) -c 'import socket; s = socket.create_connection(("127.0.0.1", 8444), 0.5); s.close()' 2>/dev/null; then \
	        kubectl --context "$(INSTALLATION)" -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444 >"$$tmp/pf.log" 2>&1 & pf_pid=$$!; \
	        $(PYTHON) -c 'import socket, sys, time; end = time.time() + 15; \
	          exec("while time.time() < end:\n try:\n  s = socket.create_connection((\"127.0.0.1\", 8444), 0.5); s.close(); sys.exit(0)\n except OSError:\n  time.sleep(0.2)\nsys.exit(1)")' \
	          || { cat "$$tmp/pf.log" >&2; exit 1; }; \
	      fi; \
	      secret_json=$$(aws secretsmanager get-secret-value --region "$$region" --secret-id "fabrik/$$factory/$(INSTALLATION)/argocd/argocd-deklaration" --output json); \
	      auth=$$(printf '%s' "$$secret_json" \
	        | $(PYTHON) -c 'import base64, json, sys; d = json.load(sys.stdin); t = (d.get("SecretString") or base64.b64decode(d["SecretBinary"]).decode()).strip(); print("Authorization: Basic " + base64.b64encode(("argocd-deklaration:" + t).encode()).decode())'); \
	      GIT_CONFIG_COUNT=3 \
	      GIT_CONFIG_KEY_0=http.sslCAInfo GIT_CONFIG_VALUE_0="$$tmp/ca.crt" \
	      GIT_CONFIG_KEY_1=http.curloptResolve GIT_CONFIG_VALUE_1="forgejo.zentrale.svc.cluster.local:8444:127.0.0.1" \
	      GIT_CONFIG_KEY_2=http.extraHeader GIT_CONFIG_VALUE_2="$$auth" \
	      git -C "$$decl" fetch origin main --quiet ;; \
	    *) git -C "$$decl" fetch origin main --quiet ;; \
	  esac; \
	  git -C "$$decl" show FETCH_HEAD:installation.yaml >"$$tmp/current.yaml"; \
	  diff -u --label "origin/main:installation.yaml" --label "rendered:installation.yaml" "$$tmp/current.yaml" "$$tmp/rendered.yaml"

# Each is one terragrunt run --all over every unit of the installation INSTALLATION. TG_FILTER in the environment, read by
# Terragrunt itself, narrows each to some units: TG_FILTER=./infra/cell runs that unit alone (docs/SPEC.md 8, A1).
TERRAGRUNT_ALLE = @test -n "$(INSTALLATION)" || { echo "usage: make $@ INSTALLATION=<installation>" >&2; exit 2; }; \
	terragrunt run --all --non-interactive --parallelism $(PARALLELITAET)
ausrollen-plan: toolchain
	@test -n "$(INSTALLATION)" || { echo "usage: make $@ INSTALLATION=<installation>" >&2; exit 2; }
	$(PYTHON) infra/installationen/check.py --ausrollbar "$(INSTALLATION)"
	$(TERRAGRUNT_ALLE) -- plan -lock=false

ausrollen: toolchain
	@test -n "$(INSTALLATION)" || { echo "usage: make $@ INSTALLATION=<installation>" >&2; exit 2; }
	$(PYTHON) infra/installationen/check.py --ausrollbar "$(INSTALLATION)"
	$(TERRAGRUNT_ALLE) -- apply

abbauen-plan: toolchain
	$(TERRAGRUNT_ALLE) -- plan -destroy -lock=false

# A unit that fails stops the teardown of every unit it depends on, infra/cell last; say so, they still run and cost money.
abbauen: toolchain
	$(TERRAGRUNT_ALLE) -- destroy || { echo "make abbauen FAILED: the unit named above and every unit it depends on (infra/cell" \
	  "last) are NOT destroyed and still cost money. Fix the cause, run make abbauen again, then count what is left with" \
	  "tools/ausrollen/ausserhalb-iac.md, Teardown of an installation, step 6. prevent_destroy on every unit: the" \
	  "installation has no end, or it sleeps (spec.betrieb: schlaf): wake it first (Sleeping and waking an installation)." >&2; exit 1; }

# Copies the charts without OCI upstream and this checkout's host and observability charts into the installation's
# registry, then starts the CodeBuild project of infra/cell, which copies the images of infra/spiegel/images.txt inside
# AWS, and prints its log; after infra/cell is applied from this checkout. The digests printed for paket/host-chart and
# paket/observability are spec.host.chart.digest and spec.host.observability.digest.
spiegel: toolchain
	@test -n "$(INSTALLATION)" || { echo "usage: make $@ INSTALLATION=<installation>" >&2; exit 2; }
	@set -eu; projekt=$$(cd infra/cell && terragrunt output -json spiegel_projekt 2>/dev/null) || { echo "make spiegel: infra/cell has no output" \
	  "spiegel_projekt to read: apply it from this checkout first (TG_FILTER=./infra/cell make ausrollen INSTALLATION=$(INSTALLATION))," \
	  "or log in to AWS" >&2; exit 1; }; \
	  [ "$$projekt" != null ] || { echo "make spiegel: $(INSTALLATION) has no mirror project, its registry is not its own" \
	  "(spec.registry.art is not eigen, or a rebuild uses its owner's): run make spiegel for the installation that owns it" >&2; exit 1; }; \
	  projekt=$$(printf '%s' "$$projekt" | tr -d '"'); registry=$$(cd infra/cell && terragrunt output -raw registry); \
	  region=$$($(PYTHON) -c 'import sys; sys.path.insert(0, "infra/installationen"); import check; print(check.parse_yaml(open(sys.argv[1]).read())["spec"]["region"])' "infra/installationen/$(INSTALLATION).yaml"); \
	  $(PYTHON) infra/spiegel/age.py infra/spiegel/images.txt >/dev/null; \
	  for chart in vcluster spire host observability; do infra/spiegel/chart-oci.sh "$$registry" $$chart; done; \
	  liste=$$($(PYTHON) -c 'import hashlib, json, sys; l = [x.strip() for x in open(sys.argv[1]).read().split("\n")]; \
	    c = [t for t in json.load(open(sys.argv[2]))["tools"] if t["name"] == "crane"][0]["platforms"]["linux_arm64"]; \
	    s = "\n".join([" ".join(x for x in l if x and not x.startswith("#")), c["url"], c["sha256"]]) + "\n"; \
	    print(hashlib.sha256(s.encode()).hexdigest())' infra/spiegel/images.txt tools/toolchain/versions.json); \
	  id=$$(aws codebuild start-build --region "$$region" --project-name "$$projekt" --query build.id --output text \
	    --environment-variables-override "name=ERWARTET,value=$$liste,type=PLAINTEXT"); \
	  echo "spiegel: build $$id started $$(date -u +%H:%M:%S)"; \
	  while :; do status=$$(aws codebuild batch-get-builds --region "$$region" --ids "$$id" --query 'builds[0].buildStatus' --output text); \
	    [ "$$status" != IN_PROGRESS ] && break; sleep 20; done; \
	  build=$$(aws codebuild batch-get-builds --region "$$region" --ids "$$id" --query 'builds[0]' --output json); \
	  [ "$$status" = SUCCEEDED ] || printf '%s' "$$build" | $(PYTHON) -c 'import json, sys; b = json.load(sys.stdin); \
	    [print("spiegel: phase", p["phaseType"], p.get("phaseStatus", "-"), c.get("statusCode", "-"), c["message"]) \
	     for p in b.get("phases") or [] for c in p.get("contexts") or [] if c.get("message")]'; \
	  stream=$$(printf '%s' "$$build" | $(PYTHON) -c 'import json, sys; print((json.load(sys.stdin).get("logs") or {}).get("streamName") or "")'); \
	  if [ -n "$$stream" ]; then aws logs tail --region "$$region" "/aws/codebuild/$$projekt" --log-stream-names "$$stream" --since 1d --format short 2>/dev/null \
	    || echo "spiegel: the build's log stream $$stream cannot be read"; else echo "spiegel: the build wrote no log"; fi; \
	  echo "spiegel: build $$status $$(date -u +%H:%M:%S)"; [ "$$status" = SUCCEEDED ]
