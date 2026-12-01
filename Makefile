# Two targets. Both cost money, and both say so before doing anything.
#
# The scripts themselves do not prompt. The prompt lives here, because a script
# that runs the moment you paste it is the wrong default for something that
# edits IAM and creates billable resources.

PROJECT_ID    ?= $(shell gcloud config get-value project 2>/dev/null)
LOCATION      ?= us-central1
BASELINE_PORT ?= 8080

.DEFAULT_GOAL := help

help: ## list every target
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "  project: $(PROJECT_ID)"
	@echo "  location: $(LOCATION)"
	@echo "  baseline port: $(BASELINE_PORT)"

up: ## PAID  build the warehouse, buckets and IAM, then check all 10 queries
	@test -n "$(PROJECT_ID)" || { echo "set PROJECT_ID, or run: gcloud config set project <id>"; exit 1; }
	@echo "Project:  $(PROJECT_ID)"
	@echo "Creates:  a BigQuery dataset (~500 MB), 2 Cloud Storage buckets,"
	@echo "          1 service account, and IAM bindings on this project."
	@echo "Grants:   8 roles to $$(gcloud config get-value account 2>/dev/null),"
	@echo "          including roles/iam.serviceAccountAdmin."
	@echo "Cost:     a few US dollars if left running. Remove it with: make down"
	@echo "Note:     'make down' does NOT remove those 8 role bindings."
	@read -p "Type 'execute' to confirm: " answer; \
	  [ "$$answer" = "execute" ] || { echo "aborted"; exit 1; }
	PROJECT_ID=$(PROJECT_ID) LOCATION=$(LOCATION) bash scripts/setup_lab.sh

down: ## PAID-CLEANUP  delete everything make up created, except your own roles
	@test -n "$(PROJECT_ID)" || { echo "set PROJECT_ID first"; exit 1; }
	@echo "Project: $(PROJECT_ID)"
	@echo "Deletes: catalog entries and links, both scans, the glossary, the"
	@echo "         custom types, both buckets, the thelook dataset, and the"
	@echo "         ks-enrichment-sa service account with its role bindings."
	@echo "Leaves:  the 8 role bindings on YOUR account, the enabled APIs, and"
	@echo "         anything you created only in the Console."
	@read -p "Type 'delete' to confirm: " answer; \
	  [ "$$answer" = "delete" ] || { echo "aborted"; exit 1; }
	PROJECT_ID=$(PROJECT_ID) LOCATION=$(LOCATION) bash scripts/teardown_lab.sh

baseline: ## QUERY run all 10 gold queries and generate the formatted baseline scorecard
	@test -n "$(PROJECT_ID)" || { echo "set PROJECT_ID, or run: gcloud config set project <id>"; exit 1; }
	python3 scripts/run_baseline.py \
	  --eval-file eval/eval_set.jsonl \
	  --project "$(PROJECT_ID)" \
	  --html-out out/baseline_report.html

baseline-ui: ## UI    serve the HTML baseline scorecard for Cloud Shell Web Preview
	@if [ ! -f out/index.html ]; then $(MAKE) baseline PROJECT_ID="$(PROJECT_ID)"; fi
	@echo "Serving Golden Baseline scorecard from out/ on port $(BASELINE_PORT)."
	@echo "Cloud Shell: click Web Preview (top right) -> Change port -> $(BASELINE_PORT) -> Change and Preview."
	@echo "Local:       open http://localhost:$(BASELINE_PORT)/"
	python3 -m http.server "$(BASELINE_PORT)" --directory out

check: ## FREE  verify the file set is complete and the scripts parse
	@for f in scripts/setup_lab.sh scripts/teardown_lab.sh scripts/run_baseline.py \
	          eval/eval_set.jsonl signals/data_dictionary.md; do \
	  test -f "$$f" || { echo "MISSING: $$f"; exit 1; }; \
	done
	@bash -n scripts/setup_lab.sh && bash -n scripts/teardown_lab.sh
	@python3 -m py_compile scripts/run_baseline.py
	@python3 -c "import json,sys; \
	  n=sum(1 for l in open('eval/eval_set.jsonl') if l.strip() and json.loads(l)); \
	  assert n==10, f'expected 10 questions, found {n}'; print(f'  ok  {n} questions parse')"
	@grep -q YOUR_PROJECT_ID eval/eval_set.jsonl \
	  && echo "  ok  the answer key still uses the placeholder" \
	  || { echo "FAIL: a real project id is committed in eval_set.jsonl"; exit 1; }
	@echo "ok: 5 files present, shell and python scripts parse, answer key is clean"

.PHONY: help up down baseline baseline-ui check
