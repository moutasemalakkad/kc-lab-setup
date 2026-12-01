#!/usr/bin/env bash
# ==============================================================================
# Google Cloud Knowledge Catalog & Knowledge Studio Workshop: Setup Script
# Provisions IAM, the 'thelook' Enterprise Trap Warehouse, GCS Signal/Eval
# Buckets, and Execute-Gates all 10 Benchmark Gold SQL Queries.
# ==============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
if [ -z "${PROJECT_ID}" ] || [ "${PROJECT_ID}" = "(unset)" ]; then
  echo "ERROR: PROJECT_ID is not set." >&2
  echo "Run 'gcloud projects list', then run 'gcloud config set project <PROJECT_ID>' (or 'make up PROJECT_ID=<PROJECT_ID>')." >&2
  exit 1
fi
export PROJECT_ID

if ! PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')" || [ -z "${PROJECT_NUMBER}" ]; then
  echo "ERROR: Failed to describe project '${PROJECT_ID}'." >&2
  echo "Run 'gcloud projects list', then run 'gcloud config set project <PROJECT_ID>' (or 'make up PROJECT_ID=<PROJECT_ID>')." >&2
  exit 1
fi
export PROJECT_NUMBER

if ! USER_EMAIL="$(gcloud config get-value account 2>/dev/null)" || [ -z "${USER_EMAIL}" ] || [ "${USER_EMAIL}" = "(unset)" ]; then
  echo "ERROR: No active gcloud account is configured." >&2
  echo "Run 'gcloud auth login' first, then re-run this script." >&2
  exit 1
fi
export USER_EMAIL

export LOCATION="${LOCATION:-us-central1}"
# The catalog location of a BigQuery entry follows its DATASET, not your region.
# thelook is created in the US multi-region because its source,
# bigquery-public-data.thelook_ecommerce, is there and a query cannot cross
# locations. So its entries live in locations/us, and every entry path below
# and in the tutorials must use ENTRY_LOCATION, not LOCATION.
export ENTRY_LOCATION="${ENTRY_LOCATION:-us}"
export SA="ks-enrichment-sa@${PROJECT_ID}.iam.gserviceaccount.com"
export AGENT="service-${PROJECT_NUMBER}@gcp-sa-dataplex.iam.gserviceaccount.com"
export LABELS="env=prod,domain=retail-ecommerce,data-product=thelook-analytics,owner-team=retail-bi-stewards,governance-tier=tier-1-certified,cost-center=cc-4020"

echo "==> [1/5] Configuring Dataplex location (${LOCATION}) and enabling APIs on ${PROJECT_ID}..."
gcloud config set dataplex/location "${LOCATION}"
gcloud services enable \
  --project="${PROJECT_ID}" \
  dataplex.googleapis.com \
  datalineage.googleapis.com \
  bigquery.googleapis.com \
  storage.googleapis.com \
  iamcredentials.googleapis.com \
  aiplatform.googleapis.com

echo "==> [2/5] Provisioning Dataplex Service Agent, Execution SA, and IAM bindings..."
gcloud beta services identity create --service=dataplex.googleapis.com --project="${PROJECT_ID}" || true
gcloud iam service-accounts describe "${SA}" --project="${PROJECT_ID}" >/dev/null 2>&1 || \
  gcloud iam service-accounts create ks-enrichment-sa \
    --project="${PROJECT_ID}" \
    --display-name="Knowledge Studio enrichment"

# roles/dataplex.catalogAdmin carries 0 content permissions, so it does not
# cover Context Sets. Check it yourself:
#   gcloud iam roles describe roles/dataplex.catalogAdmin \
#     --format="value(includedPermissions)" | tr ';' '\n' | grep -c content
# That prints 0. Even roles/owner omits getContextSet, requestContextChanges,
# and entries.*Context (Owner only includes createContextSet), so both
# contentCreator and contentEditor must be granted explicitly here.
for ROLE in \
  roles/dataplex.catalogAdmin \
  roles/dataplex.contentCreator \
  roles/dataplex.contentEditor \
  roles/dataplex.dataDomainAdmin \
  roles/dataplex.dataProductsAdmin \
  roles/dataplex.dataScanAdmin \
  roles/iam.serviceAccountAdmin \
  roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="user:${USER_EMAIL}" --role="${ROLE}" --quiet >/dev/null
done

for ROLE in \
  roles/dataplex.catalogEditor \
  roles/dataplex.catalogViewer \
  roles/dataplex.contentEditor \
  roles/serviceusage.serviceUsageConsumer \
  roles/bigquery.dataViewer \
  roles/bigquery.jobUser \
  roles/bigquery.resourceViewer \
  roles/storage.objectViewer; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${SA}" --role="${ROLE}" --quiet >/dev/null
done

for ROLE in \
  roles/iam.serviceAccountTokenCreator \
  roles/bigquery.dataViewer \
  roles/bigquery.resourceViewer; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${AGENT}" --role="${ROLE}" --quiet >/dev/null
done

echo "==> [3/5] Provisioning 'thelook' BigQuery dataset & Enterprise Trap tables..."
bq query --project_id="${PROJECT_ID}" --use_legacy_sql=false \
  "CREATE SCHEMA IF NOT EXISTS \`${PROJECT_ID}.thelook\` OPTIONS(location='US')"

bq update \
  --description "Retail ecommerce data for the TheLook Analytics data product: orders, line items, products, customers and distribution centers, plus the ERP sales fact table. The authoritative fact table is tbl_rtl_sls_pc9_dly. orders_legacy_archive_v1 is deprecated. Owned by Retail BI Stewards; refreshed daily." \
  --set_label env:prod \
  --set_label domain:retail-ecommerce \
  --set_label data-product:thelook-analytics \
  --set_label owner-team:retail-bi-stewards \
  --set_label governance-tier:tier-1-certified \
  --set_label cost-center:cc-4020 \
  "${PROJECT_ID}:thelook"

for T in orders order_items products users distribution_centers; do
  bq query --project_id="${PROJECT_ID}" --use_legacy_sql=false \
    "CREATE OR REPLACE TABLE \`${PROJECT_ID}.thelook.${T}\` AS SELECT * FROM \`bigquery-public-data.thelook_ecommerce.${T}\`"
done

# Trap 1: Deprecated Decoy Table (Stale pre-2022 archive)
bq query --project_id="${PROJECT_ID}" --use_legacy_sql=false "
CREATE OR REPLACE TABLE \`${PROJECT_ID}.thelook.orders_legacy_archive_v1\` AS
SELECT * FROM \`${PROJECT_ID}.thelook.orders\`
WHERE EXTRACT(YEAR FROM created_at) < 2022"

# Trap 2: Cryptic ERP Fact Table (tbl_rtl_sls_pc9_dly)
bq query --project_id="${PROJECT_ID}" --use_legacy_sql=false "
CREATE OR REPLACE TABLE \`${PROJECT_ID}.thelook.tbl_rtl_sls_pc9_dly\` AS
SELECT
  oi.id AS ln_itm_id,
  oi.order_id AS ord_id,
  oi.user_id AS cust_id,
  oi.product_id AS pc9_style_id,
  DATE(oi.created_at) AS trx_dt,
  DATE_DIFF(DATE(oi.delivered_at), DATE(oi.created_at), DAY) AS fulf_days,
  CASE oi.status
    WHEN 'Complete' THEN 'C'
    WHEN 'Returned' THEN 'R'
    WHEN 'Cancelled' THEN 'X'
    WHEN 'Shipped' THEN 'S'
    ELSE 'P'
  END AS ord_stat_cd,
  1 AS sls_u_qty,
  oi.sale_price AS grs_rev_usd,
  p.cost AS unit_cogs_usd,
  p.category AS prod_cat_desc,
  p.department AS dept_nm,
  p.brand AS brand_nm
FROM \`${PROJECT_ID}.thelook.order_items\` oi
JOIN \`${PROJECT_ID}.thelook.products\` p ON oi.product_id = p.id"

echo "==> [4/5] Creating GCS buckets and generating Grounding Dictionary + Eval Set..."
for B in ks-signals ks-eval; do
  gcloud storage buckets describe "gs://${PROJECT_ID}-${B}" >/dev/null 2>&1 || \
    gcloud storage buckets create "gs://${PROJECT_ID}-${B}" \
      --project="${PROJECT_ID}" \
      --location="${LOCATION}" \
      --uniform-bucket-level-access
  gcloud storage buckets update "gs://${PROJECT_ID}-${B}" --update-labels="${LABELS}"
done

# The answer key has one source: eval/eval_set.jsonl. This file used to carry a
# second copy, and a second copy is how the two drift apart. Substitute the
# project into a temporary copy instead of editing the tracked file.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sed "s/YOUR_PROJECT_ID/${PROJECT_ID}/g" "${SCRIPT_DIR}/../eval/eval_set.jsonl" > /tmp/eval_set.jsonl
if grep -q YOUR_PROJECT_ID /tmp/eval_set.jsonl; then
  echo "ERROR: the project id was not substituted into the answer key." >&2
  exit 1
fi

gcloud storage cp "${SCRIPT_DIR}/../signals/data_dictionary.md" "gs://${PROJECT_ID}-ks-signals/"
gcloud storage cp /tmp/eval_set.jsonl "gs://${PROJECT_ID}-ks-eval/eval_set.jsonl"

echo "==> [5/5] Execute-Gating all 10 Gold SQL Queries against ${PROJECT_ID}.thelook..."
python3 - /tmp/eval_set.jsonl "${PROJECT_ID}" <<'PY'
import json, subprocess, sys
path, project = sys.argv[1], sys.argv[2]
for idx, line in enumerate(open(path), 1):
    item = json.loads(line)
    name = item["display_name"]
    sql = item["evaluation_request"]["golden_response"]["text"]
    out = subprocess.check_output(
        ["bq", "query", f"--project_id={project}", "--use_legacy_sql=false", "--format=json", sql]
    ).decode()
    rows = json.loads(out)
    assert len(rows) > 0, f"Execute-gate failed: {name} returned 0 rows!"
    print(f"  ✅ [{idx:02d}/10] {name}: {len(rows)} row(s) -> {rows[0]}")
PY
echo "🎉 Lab setup and execute-gate complete!"
