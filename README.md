# Knowledge Catalog lab setup

One command builds a small BigQuery warehouse that an AI agent gets wrong, so
you can try grounding it with Google Cloud Knowledge Catalog. One command
deletes everything again.

This repo is only the setup. There is no tutorial here.

```bash
git clone https://github.com/moutasemalakkad/kc-lab-setup.git
cd kc-lab-setup
export PROJECT_ID="your-project"
make up            # asks you to type 'execute' first
make baseline      # re-run the 10 gold queries and print the formatted scorecard
make baseline-ui   # serve the HTML scorecard on port 8080 (Cloud Shell Web Preview)
make down          # deletes everything it created
```

## Read this before you run it

**It costs money.** BigQuery storage for about 500 MB of copied tables, two
Cloud Storage buckets holding 7 KB, and the queries the setup runs. A few US
dollars if you leave it up for a week. `make down` removes all of it.

**It changes IAM on your project.** `make up` grants **your own account** eight
roles so the later steps work:

```
roles/dataplex.catalogAdmin        roles/dataplex.dataProductsAdmin
roles/dataplex.contentCreator      roles/dataplex.dataScanAdmin
roles/dataplex.contentEditor       roles/iam.serviceAccountAdmin
roles/dataplex.dataDomainAdmin     roles/iam.serviceAccountUser
```

`contentCreator` and `contentEditor` are in that list for a reason worth
knowing: `roles/dataplex.catalogAdmin` has 0 content permissions, so it does
not cover Context Sets. Check it:

```bash
gcloud iam roles describe roles/dataplex.catalogAdmin \
  --format="value(includedPermissions)" | tr ';' '\n' | grep -c content
```

That prints `0`. Even `roles/owner` omits `getContextSet`,
`requestContextChanges`, and `entries.*Context` (Owner only includes
`createContextSet`), so even a Project Owner hits Context Set permission errors
without explicit `contentCreator` and `contentEditor` grants.

`roles/iam.serviceAccountAdmin` is a broad grant. Use a scratch project, not a
shared one. **`make down` does not remove these role bindings**: delete the
project, or remove them by hand.

**It creates a service account** named `ks-enrichment-sa` and grants it read
access to BigQuery and Cloud Storage, plus the Dataplex service agent the
permissions it needs to run a scan.

## What you need first

- A Google Cloud project with billing enabled, that you can create resources in
- `gcloud` and `bq` installed
- **Both** logins. They are different credentials and you need each:

```bash
gcloud auth login                      # for gcloud and bq commands
gcloud auth application-default login  # for the REST calls in teardown
```

  `make down` calls `gcloud auth application-default print-access-token`. Skip
  the second login and teardown fails partway through.

- `python3`, used only to run the ten check queries at the end
- Owner or equivalent on the project, because step 2 edits IAM

## What it builds

| Step | What happens |
|---|---|
| 1 | Sets the Dataplex location and enables 6 APIs |
| 2 | Creates the service account and the IAM bindings above |
| 3 | Creates the `thelook` dataset and its tables |
| 4 | Creates two Cloud Storage buckets and uploads two small files |
| 5 | Runs all ten gold queries in parallel, prints the Golden Baseline scorecard, and writes the HTML report |

Step 3 copies five tables from the public `bigquery-public-data.thelook_ecommerce`
dataset, then derives two more that are the point of the exercise:

- **`tbl_rtl_sls_pc9_dly`**: the same sales data with cryptic column names.
  `grs_rev_usd` is revenue, `ord_stat_cd` is a one-letter status where `C` means
  settled and `R` means returned, `sls_u_qty` is always 1 because a row is one
  unit. Nothing in the schema says any of that, which is why an agent asked for
  net revenue counts returned and cancelled orders too.
- **`orders_legacy_archive_v1`**: a stale copy of pre-2022 orders. It looks
  like a reasonable table to query and is the wrong answer every time.

Step 5 calls `scripts/run_baseline.py`. It executes all ten gold queries in
parallel, fails if any query errors or returns zero rows, prints a grouped
Golden Baseline scorecard to the terminal, and writes a self-contained HTML
scorecard to `out/baseline_report.html` and `out/index.html`.

## Golden Baseline scorecard (`make baseline` and `make baseline-ui`)

You can regenerate the baseline scorecard at any time after `make up` without
rebuilding the warehouse:

```bash
make baseline
```

`make baseline` runs `scripts/run_baseline.py` (pure Python standard library, no
`pip install` needed), keeps `eval/eval_set.jsonl` untouched on disk, and prints
two groups:

- **Part A (5 Core Live Chat Probes, Lab 1 Section 4)**: `Q1`, `Q2`, `Q3`, `Q5`,
  and `Q6`, with formatted USD, percent, and full Top-5 answers, the hidden
  business rule tested by each probe, a compact shorthand/status key (`MB`,
  `WT`, `OW`, `SW`, `'C'/'R'/'X'/'S'/'P'`), and the 5 copy-pasteable `@BqJobs`
  prompts for Knowledge Catalog > Studio > New chat.
- **Part B (5 Extended Enrichment Benchmarks, Lab 3)**: `Q4`, `Q7`, `Q8`, `Q9`,
  and `Q10` (top 5 rows in the CLI for multi-country queries, full row sets in
  the HTML report).

To inspect the self-contained HTML scorecard in a browser or Cloud Shell Web
Preview:

```bash
make baseline-ui                    # serves out/ on port 8080 (override with BASELINE_PORT=...)
```

If `out/index.html` is missing, `make baseline-ui` runs `make baseline` first.
In Cloud Shell, open **Web Preview** (top right) > **Change port** > `8080` >
**Change and Preview**. The HTML scorecard requires no external CDNs and
includes one-click copy buttons for all 5 `@BqJobs` prompts, expandable Gold SQL
blocks, a Shorthand & Status Cheat Sheet, and a `localStorage`-backed Section 4
tracker (`Not run`, `Failed as expected`, `Matched baseline`).

## The two data files

| File | What it is |
|---|---|
| `eval/eval_set.jsonl` | Ten questions, each with the correct SQL. 10 lines |
| `signals/data_dictionary.md` | The business rules, written in plain prose |

`eval_set.jsonl` holds `YOUR_PROJECT_ID` as a placeholder. The setup substitutes
your project into a copy in `/tmp` and uploads that, and it never edits the
tracked file. If the substitution fails, the script stops rather than uploading
a broken answer key.

`data_dictionary.md` is the input a Knowledge Catalog enrichment task reads. It
is a worked example of what useful grounding prose looks like: which table is
authoritative, what the grain is, which table never to query, and the join key.

## Regions, and the one thing people get wrong

```bash
LOCATION="${LOCATION:-us-central1}"        # where scans and buckets live
ENTRY_LOCATION="${ENTRY_LOCATION:-us}"     # where the catalog entries live
```

These are different on purpose. A BigQuery table's catalog entry lives in the
location of its **dataset**, not the region you ran anything in. `thelook` is
created in the `US` multi-region because its source is there and a query cannot
cross locations, so its entries are at `locations/us`.

Call the catalog with `us`, not `us-central1`, or you get an empty answer and no
error.

## Cleaning up

```bash
make down
```

Seven steps. It removes the entry links, entries and entry groups, the profile
and quality scans, the glossary and its terms, the custom aspect and entry
types, both buckets, the `thelook` dataset, and finally the `ks-enrichment-sa`
service account together with its eight role bindings.

**What it leaves behind,** on purpose or because it cannot:

- **The eight roles granted to your own account.** Removing them mid-teardown
  could revoke the permission teardown still needs. Remove them by hand, or
  delete the project.
- **The six enabled APIs.** Harmless, and they cost nothing.
- **Anything created only in the Console**, such as enrichment workflows, Data
  Products or Data Domains. The script says so when it finishes.

If the project existed only for this, deleting the project is cleaner than
`make down`.

## Running the scripts directly

`make` only adds the confirmation prompt. These are the same thing:

```bash
bash scripts/setup_lab.sh
bash scripts/teardown_lab.sh
python3 scripts/run_baseline.py --project "${PROJECT_ID}"
```

They read `PROJECT_ID`, `LOCATION` and `ENTRY_LOCATION` from the environment and
fall back to your `gcloud config` and `us-central1`.

## Licence

Apache 2.0. See `LICENSE`.

The copied tables come from Google's public `thelook_ecommerce` sample dataset.
The cryptic column names, the decoy table, the ten questions and the data
dictionary are written for this exercise.
