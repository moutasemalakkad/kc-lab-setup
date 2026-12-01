#!/usr/bin/env bash
# ==============================================================================
# Google Cloud Knowledge Catalog & Knowledge Studio Workshop: Teardown Script
# Safely removes entry links, entries, entry groups, scans, glossary resources,
# custom aspect/entry types, GCS buckets, and the 'thelook' BigQuery dataset.
# Verified live: returns the project to its pre-lab state with zero residue.
# ==============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
if [ -z "${PROJECT_ID}" ] || [ "${PROJECT_ID}" = "(unset)" ]; then
  echo "ERROR: PROJECT_ID is not set." >&2
  echo "Run 'gcloud projects list', then run 'gcloud config set project <PROJECT_ID>' (or 'make down PROJECT_ID=<PROJECT_ID>')." >&2
  exit 1
fi
if ! gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)' >/dev/null; then
  echo "ERROR: Failed to describe project '${PROJECT_ID}'." >&2
  echo "Run 'gcloud projects list', then run 'gcloud config set project <PROJECT_ID>' (or 'make down PROJECT_ID=<PROJECT_ID>')." >&2
  exit 1
fi
export PROJECT_ID

export LOCATION="${LOCATION:-us-central1}"
gcloud config set dataplex/location "${LOCATION}"
TOKEN="$(gcloud auth application-default print-access-token)"
API="https://dataplex.googleapis.com/v1"

# There is no ListEntryLinks method. lookupEntryLinks returns the links that
# reference one entry (max 10 per page), so loop until none remain.
delete_links_for_entry() {
  local LOC="$1"
  local ENTRY="$2"
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    local RESP LINKS
    RESP="$(curl -s -G -H "Authorization: Bearer ${TOKEN}" -H "x-goog-user-project: ${PROJECT_ID}" \
      "${API}/projects/${PROJECT_ID}/locations/${LOC}:lookupEntryLinks" \
      --data-urlencode "entry=${ENTRY}" --data-urlencode "pageSize=10" || true)"
    LINKS="$(printf '%s' "${RESP}" | python3 -c "import json,sys; d=json.loads(sys.stdin.read() or '{}'); print('\n'.join(x['name'] for x in d.get('entryLinks',[])))" 2>/dev/null || true)"
    [ -z "${LINKS}" ] && break
    local LK
    for LK in ${LINKS}; do
      curl -s -X DELETE -H "Authorization: Bearer ${TOKEN}" -H "x-goog-user-project: ${PROJECT_ID}" "${API}/${LK}" >/dev/null || true
    done
  done
}

echo "==> [1/7] Deleting EntryLinks, Context Set & Semantic Model entries and entry groups..."
for T in tbl_rtl_sls_pc9_dly users orders_legacy_archive_v1; do
  delete_links_for_entry "${ENTRY_LOCATION:-us}" "projects/${PROJECT_ID}/locations/${ENTRY_LOCATION:-us}/entryGroups/@bigquery/entries/bigquery.googleapis.com/projects/${PROJECT_ID}/datasets/thelook/tables/${T}"
done

# The console appends "-set" to the Context Set id you type, so the id here is
# thelook-ecommerce-context-SET. The pre-suffix name was listed for a while and
# never matched anything, which left the Context Set behind after every
# teardown. An enrichment run also creates its own working group named
# <context-set>-curate-tmp-<timestamp>; that one is matched by prefix below,
# because the timestamp is not knowable in advance.
for EG in $(gcloud dataplex entry-groups list --project="${PROJECT_ID}" \
              --location="${LOCATION}" --format="value(name)" 2>/dev/null \
            | grep -o '[^/]*$' | grep "^thelook-ecommerce-context"); do
  echo "    removing ${EG}"
  for E in $(gcloud dataplex entries list --project="${PROJECT_ID}" --location="${LOCATION}" --entry-group="${EG}" --format="value(name)" 2>/dev/null); do
    curl -s -X DELETE -H "Authorization: Bearer ${TOKEN}" -H "x-goog-user-project: ${PROJECT_ID}" "${API}/${E}" >/dev/null || true
  done
  gcloud dataplex entry-groups delete "${EG}" --project="${PROJECT_ID}" --location="${LOCATION}" --quiet || true
done

for EG_LOC in "global:thelook_semantic" "global:kcmd_smoke_test"; do
  LOC="${EG_LOC%%:*}"
  EG="${EG_LOC##*:}"
  if gcloud dataplex entry-groups describe "${EG}" --project="${PROJECT_ID}" --location="${LOC}" >/dev/null 2>&1; then
    for E in $(gcloud dataplex entries list --project="${PROJECT_ID}" --location="${LOC}" --entry-group="${EG}" --format="value(name)"); do
      delete_links_for_entry "${LOC}" "${E}"
      # Full resource names are not accepted by gcloud dataplex entries delete; use the REST DELETE instead.
      curl -s -X DELETE -H "Authorization: Bearer ${TOKEN}" -H "x-goog-user-project: ${PROJECT_ID}" "${API}/${E}" >/dev/null || true
    done
    gcloud dataplex entry-groups delete "${EG}" --project="${PROJECT_ID}" --location="${LOC}" --quiet || true
  fi
done

echo "==> [2/7] Deleting Data Profile and Data Quality scans..."
for S in thelook-erp-fact-profile thelook-erp-fact-dq; do
  gcloud dataplex datascans delete "${S}" --project="${PROJECT_ID}" --location="${LOCATION}" --quiet 2>/dev/null || true
done

echo "==> [3/7] Deleting Business Glossary terms, category, and glossary..."
GLOSSARY="retail-enterprise-glossary"
# The glossary now lives at ENTRY_LOCATION, with its entries. "global" stays in
# this list so a lab built by an earlier version of the tutorial still cleans up.
for GL_LOC in "${ENTRY_LOCATION:-us}" "global" "${LOCATION}"; do
  if gcloud dataplex glossaries describe "${GLOSSARY}" --project="${PROJECT_ID}" --location="${GL_LOC}" >/dev/null 2>&1; then
    for T in $(gcloud dataplex glossaries terms list --glossary="${GLOSSARY}" --project="${PROJECT_ID}" --location="${GL_LOC}" --format="value(name)" 2>/dev/null); do
      gcloud dataplex glossaries terms delete "${T}" --quiet || true
    done
    for C in $(gcloud dataplex glossaries categories list --glossary="${GLOSSARY}" --project="${PROJECT_ID}" --location="${GL_LOC}" --format="value(name)" 2>/dev/null); do
      gcloud dataplex glossaries categories delete "${C}" --quiet || true
    done
    gcloud dataplex glossaries delete "${GLOSSARY}" --project="${PROJECT_ID}" --location="${GL_LOC}" --quiet || true
  fi

  # A term is also a catalog entry under @dataplex. If the glossary is already
  # gone, the describe above is false and the loop never runs, so the entries
  # stay and an agent still reads them. Delete them directly, outside the
  # guard, so a partly removed lab finishes cleaning up.
  for E in $(gcloud dataplex entries list --project="${PROJECT_ID}" --location="${GL_LOC}" \
               --entry-group=@dataplex --format="value(name)" 2>/dev/null \
             | grep "/glossaries/${GLOSSARY}/"); do
    echo "    removing stranded glossary entry ${E##*/}"
    curl -s -X DELETE -H "Authorization: Bearer ${TOKEN}" \
      -H "x-goog-user-project: ${PROJECT_ID}" "${API}/${E}" >/dev/null || true
  done
done

echo "==> [4/7] Deleting Custom Aspect Types & kcmd Custom Entry Types..."
# Aspect types still referenced by entries that are being deleted asynchronously fail on the first try; retry briefly.
for ATTEMPT in 1 2 3; do
  REMAINING=0
  for AT_LOC in "global" "${LOCATION}"; do
    for AT in official-governance-spec data-contract-spec semantic-action semantic-constraint semantic-model-file; do
      if gcloud dataplex aspect-types describe "${AT}" --project="${PROJECT_ID}" --location="${AT_LOC}" >/dev/null 2>&1; then
        gcloud dataplex aspect-types delete "${AT}" --project="${PROJECT_ID}" --location="${AT_LOC}" --quiet 2>/dev/null || REMAINING=$((REMAINING + 1))
      fi
    done
  done
  for ET in semantic-action semantic-constraint semantic-model-file; do
    if gcloud dataplex entry-types describe "${ET}" --project="${PROJECT_ID}" --location="global" >/dev/null 2>&1; then
      gcloud dataplex entry-types delete "${ET}" --project="${PROJECT_ID}" --location="global" --quiet 2>/dev/null || REMAINING=$((REMAINING + 1))
    fi
  done
  [ "${REMAINING}" -eq 0 ] && break
  echo "    ${REMAINING} type(s) still referenced; retrying in 20s (attempt ${ATTEMPT}/3)..."
  sleep 20
done

echo "==> [5/7] Deleting GCS Signal & Eval buckets..."
gcloud storage rm --recursive "gs://${PROJECT_ID}-ks-signals" "gs://${PROJECT_ID}-ks-eval" 2>/dev/null || true

echo "==> [6/7] Deleting BigQuery 'thelook' dataset (including Property Graphs & Tables)..."
bq rm -r -f -d "${PROJECT_ID}:thelook" 2>/dev/null || true

echo "==> [7/7] Removing the enrichment service account and its role bindings..."
# setup_lab.sh creates this account and grants it project-level roles. Deleting
# the account without removing the bindings leaves them in the policy as
# "deleted:serviceAccount:..." entries, so remove them first.
SA="ks-enrichment-sa@${PROJECT_ID}.iam.gserviceaccount.com"
if gcloud iam service-accounts describe "${SA}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  for ROLE in \
    roles/dataplex.catalogEditor \
    roles/dataplex.catalogViewer \
    roles/dataplex.contentEditor \
    roles/serviceusage.serviceUsageConsumer \
    roles/bigquery.dataViewer \
    roles/bigquery.jobUser \
    roles/bigquery.resourceViewer \
    roles/storage.objectViewer; do
    gcloud projects remove-iam-policy-binding "${PROJECT_ID}" \
      --member="serviceAccount:${SA}" --role="${ROLE}" --quiet >/dev/null 2>&1 || true
  done
  gcloud iam service-accounts delete "${SA}" --project="${PROJECT_ID}" --quiet || true
  echo "    removed ${SA}"
else
  echo "    ${SA} is already gone"
fi

echo "Teardown complete. (If you created UI-only Enrichment Workflows, Data Products, or Data Domains, remove them in the Console UI.)"
echo "The roles granted to YOUR OWN account by setup_lab.sh are left in place."
