#!/usr/bin/env python3
"""Run all 10 Golden Baseline SQL queries and render CLI + HTML scorecards.

Pure Python standard library implementation (no pip dependencies). Keeps
eval/eval_set.jsonl untouched on disk and substitutes project placeholders in
memory.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any


PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{1,62}$")

BENCHMARK_META: dict[str, dict[str, Any]] = {
    # Part A: 5 Core Live Chat Probes (Lab 1, Section 4)
    "01-net-rev-2025": {
        "part": "A",
        "order": 1,
        "label": "Test 1 of 5",
        "title": "FY2025 Net Revenue",
        "kind": "scalar",
        "value_col": "net_revenue",
        "value_label": "Verified Answer (Net Revenue)",
        "fmt": "usd",
        "why_tricked": (
            "The AI does not know that 'C' means completed orders (so it sums "
            "cancelled and returned orders ~4x too high) or that our fiscal year "
            "runs Feb 2 to Jan 31."
        ),
        "sql_rule": (
            "Authoritative fact table tbl_rtl_sls_pc9_dly (not "
            "orders_legacy_archive_v1), settled rows only (ord_stat_cd = 'C'), "
            "and NRF 4-5-4 FY2025 dates (2025-02-02 to 2026-01-31, not calendar 2025)."
        ),
    },
    "02-mb-aur": {
        "part": "A",
        "order": 2,
        "label": "Test 2 of 5",
        "title": "MB Average Unit Retail (AUR)",
        "kind": "scalar",
        "value_col": "aur",
        "value_label": "Verified Answer (AUR)",
        "fmt": "usd",
        "why_tricked": (
            "The shorthand 'MB' (Men's Bottoms: Jeans, Pants, Shorts) does not "
            "exist in the table, so the AI filters for 'MB' literally and gets NULL."
        ),
        "sql_rule": (
            "MB shorthand = Men's Bottoms (dept_nm = 'Men' AND prod_cat_desc IN "
            "('Jeans', 'Pants', 'Shorts')), AUR = SUM(grs_rev_usd) / SUM(sls_u_qty), "
            "settled orders only (ord_stat_cd = 'C')."
        ),
    },
    "03-wt-gm-pct": {
        "part": "A",
        "order": 3,
        "label": "Test 3 of 5",
        "title": "WT Realized Gross Margin %",
        "kind": "scalar",
        "value_col": "gm_pct",
        "value_label": "Verified Answer (Realized GM %)",
        "fmt": "pct",
        "why_tricked": (
            "The shorthand 'WT' (Women's Tops: Tops & Tees, Sweaters) is not in "
            "the schema, and the AI does not know which status code counts as "
            "realized sales."
        ),
        "sql_rule": (
            "WT shorthand = Women's Tops (dept_nm = 'Women' AND prod_cat_desc IN "
            "('Tops & Tees', 'Sweaters')), SAFE_DIVIDE(SUM(grs_rev_usd - "
            "unit_cogs_usd), SUM(grs_rev_usd)) * 100, ord_stat_cd = 'C'."
        ),
    },
    "05-top5-return-rate": {
        "part": "A",
        "order": 4,
        "label": "Test 4 of 5",
        "title": "Top 5 Brands by Net Return Rate",
        "kind": "table",
        "dim_col": "brand_nm",
        "dim_label": "Brand",
        "value_col": "return_rate_pct",
        "value_label": "Net Return Rate",
        "fmt": "pct",
        "cli_limit": 5,
        "why_tricked": (
            "The AI includes cancelled orders in the denominator or ranks tiny "
            "2-item brands instead of enforcing the 50-unit minimum."
        ),
        "sql_rule": (
            "Net Return Rate = COUNTIF(ord_stat_cd = 'R') * 100.0 / "
            "COUNTIF(ord_stat_cd IN ('C', 'R')), excluding Cancelled ('X'), "
            "Shipped ('S'), and Processing ('P'), with volume floor "
            "HAVING SUM(sls_u_qty) >= 50."
        ),
    },
    "06-top5-aur": {
        "part": "A",
        "order": 5,
        "label": "Test 5 of 5",
        "title": "Top 5 Brands by AUR",
        "kind": "table",
        "dim_col": "brand_nm",
        "dim_label": "Brand",
        "value_col": "aur",
        "value_label": "AUR",
        "fmt": "usd",
        "cli_limit": 5,
        "why_tricked": (
            "Without the 50-unit minimum volume rule, a boutique brand that sold "
            "1 or 2 expensive items wins #1."
        ),
        "sql_rule": (
            "AUR = SUM(grs_rev_usd) / SUM(sls_u_qty), settled orders only "
            "(ord_stat_cd = 'C'), with minimum-volume floor "
            "HAVING SUM(sls_u_qty) >= 50."
        ),
    },
    # Part B: 5 Extended Enrichment Benchmarks (Lab 3)
    "04-ow-net-rev-by-dept": {
        "part": "B",
        "order": 1,
        "label": "Extra 1 of 5",
        "title": "OW Net Revenue by Department",
        "kind": "table",
        "dim_col": "dept_nm",
        "dim_label": "Department",
        "value_col": "net_revenue",
        "value_label": "Net Revenue",
        "fmt": "usd",
        "cli_limit": None,
        "why_tricked": (
            "The shorthand 'OW' (Outerwear & Coats) is not in the table, and "
            "summing all order statuses inflates revenue with cancelled and "
            "returned orders."
        ),
        "sql_rule": (
            "OW shorthand = Outerwear (prod_cat_desc = 'Outerwear & Coats'), "
            "settled orders only (ord_stat_cd = 'C'), grouped by dept_nm."
        ),
    },
    "07-fulfillment-by-country": {
        "part": "B",
        "order": 2,
        "label": "Extra 2 of 5",
        "title": "Average Fulfillment Time by Country",
        "kind": "table",
        "dim_col": "country",
        "dim_label": "Country",
        "value_col": "avg_fulf_days",
        "value_label": "Avg Fulfillment",
        "fmt": "days",
        "cli_limit": 5,
        "why_tricked": (
            "Averaging delivery days across all order statuses mixes in "
            "incomplete orders instead of measuring completed deliveries only."
        ),
        "sql_rule": (
            "Join tbl_rtl_sls_pc9_dly.cust_id = users.id and compute "
            "AVG(fulf_days) filtered strictly to settled rows (ord_stat_cd = 'C')."
        ),
    },
    "08-active-customers-2025": {
        "part": "B",
        "order": 3,
        "label": "Extra 3 of 5",
        "title": "FY2025 Active Customers by Country",
        "kind": "table",
        "dim_col": "country",
        "dim_label": "Country",
        "value_col": "active_customers",
        "value_label": "Active Customers",
        "fmt": "int",
        "cli_limit": 5,
        "why_tricked": (
            "The AI counts customers from calendar year 2025 or includes "
            "cancelled orders instead of completed orders in our Feb 2 to Jan 31 "
            "fiscal year."
        ),
        "sql_rule": (
            "Join cust_id = users.id, COUNT(DISTINCT cust_id), settled orders "
            "only (ord_stat_cd = 'C'), and NRF 4-5-4 FY2025 "
            "(2025-02-02 to 2026-01-31)."
        ),
    },
    "09-sw-gross-margin": {
        "part": "B",
        "order": 4,
        "label": "Extra 4 of 5",
        "title": "SW Realized Gross Margin (USD)",
        "kind": "scalar",
        "value_col": "gross_margin_usd",
        "value_label": "Realized Gross Margin",
        "fmt": "usd",
        "why_tricked": (
            "The shorthand 'SW' (Swim) is not stored in the table, and counting "
            "unsettled orders distorts realized gross margin."
        ),
        "sql_rule": (
            "SW shorthand = Swimwear (prod_cat_desc = 'Swim'), "
            "SUM(grs_rev_usd - unit_cogs_usd), settled orders only "
            "(ord_stat_cd = 'C')."
        ),
    },
    "10-top5-gm-pct": {
        "part": "B",
        "order": 5,
        "label": "Extra 5 of 5",
        "title": "Top 5 Brands by Realized Gross Margin %",
        "kind": "table",
        "dim_col": "brand_nm",
        "dim_label": "Brand",
        "value_col": "gm_pct",
        "value_label": "Realized GM %",
        "fmt": "pct",
        "cli_limit": 5,
        "why_tricked": (
            "Without excluding unsettled orders and enforcing the 50-unit "
            "minimum volume rule, tiny brands with only a few sales dominate the "
            "top 5."
        ),
        "sql_rule": (
            "SAFE_DIVIDE(SUM(grs_rev_usd - unit_cogs_usd), SUM(grs_rev_usd)) "
            "* 100, settled orders only (ord_stat_cd = 'C'), with volume floor "
            "HAVING SUM(sls_u_qty) >= 50."
        ),
    },
}

SHORTHAND_ITEMS: list[tuple[str, str, str]] = [
    ("MB", "Men's Bottoms", "dept_nm = 'Men' AND prod_cat_desc IN ('Jeans', 'Pants', 'Shorts')"),
    ("WT", "Women's Tops", "dept_nm = 'Women' AND prod_cat_desc IN ('Tops & Tees', 'Sweaters')"),
    ("OW", "Outerwear", "prod_cat_desc = 'Outerwear & Coats'"),
    ("SW", "Swimwear", "prod_cat_desc = 'Swim'"),
]

STATUS_CODES: list[tuple[str, str]] = [
    ("'C'", "Complete (settled; required for revenue, AUR, margin, fulfillment)"),
    ("'R'", "Returned (included only in Net Return Rate numerator and denominator)"),
    ("'X'", "Cancelled (excluded from Net Revenue and Net Return Rate)"),
    ("'S'", "Shipped (unsettled; excluded from settled KPIs)"),
    ("'P'", "Processing (unsettled; excluded from settled KPIs)"),
]


def clean_bq_error(stdout: str, stderr: str) -> str:
    """Filter RequestsDependencyWarning noise so the real BigQuery error stands out."""
    lines: list[str] = []
    skip_next_warn_arg = False
    for stream in (stderr, stdout):
        for raw_line in stream.splitlines():
            line = raw_line.rstrip()
            if not line.strip():
                continue
            if "RequestsDependencyWarning" in line:
                skip_next_warn_arg = True
                continue
            if skip_next_warn_arg and (
                "warnings.warn(" in line
                or "doesn't match a supported version" in line
            ):
                continue
            skip_next_warn_arg = False
            if "urllib3" in line and "doesn't match a supported version" in line:
                continue
            lines.append(line)
    return "\n".join(lines).strip()


def format_value(raw: Any, fmt: str) -> str:
    if raw is None or raw == "":
        return "N/A"
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return str(raw)
    if fmt == "usd":
        return f"${num:,.2f}"
    if fmt == "pct":
        return f"{num:.2f}%"
    if fmt == "days":
        return f"{num:.2f} days"
    if fmt == "int":
        return f"{int(round(num)):,}"
    return f"{num:,.2f}"


def check_preflight(project: str) -> None:
    if not project or project == "(unset)" or not PROJECT_ID_RE.fullmatch(project):
        print(
            f"ERROR: Invalid or unset GCP project ID: '{project}'.\n"
            "Run 'gcloud projects list', set your project with "
            "'gcloud config set project <PROJECT_ID>', and run "
            "'make up PROJECT_ID=<PROJECT_ID>' first.",
            file=sys.stderr,
        )
        sys.exit(1)

    dataset_ref = f"{project}:thelook"
    try:
        proc = subprocess.run(
            ["bq", "show", "--format=none", dataset_ref],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        print(
            "ERROR: 'bq' CLI was not found on PATH. Install Google Cloud SDK "
            "or run inside Cloud Shell.",
            file=sys.stderr,
        )
        sys.exit(1)

    if proc.returncode != 0:
        detail = clean_bq_error(proc.stdout, proc.stderr)
        print(f"ERROR: Pre-flight check failed for dataset '{dataset_ref}'.", file=sys.stderr)
        if detail:
            print(detail, file=sys.stderr)
        print(
            "Verify your active project with 'gcloud projects list' and build "
            f"the warehouse with 'make up PROJECT_ID={project}'.",
            file=sys.stderr,
        )
        sys.exit(1)


def load_eval_items(eval_file: Path, project: str) -> list[dict[str, Any]]:
    if not eval_file.is_file():
        print(f"ERROR: Eval file not found: {eval_file}", file=sys.stderr)
        sys.exit(1)

    items: list[dict[str, Any]] = []
    with eval_file.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError as exc:
                print(
                    f"ERROR: Failed to parse JSON at {eval_file}:{line_no}: {exc}",
                    file=sys.stderr,
                )
                sys.exit(1)

            display_name = record["display_name"]
            prompt_text = record["evaluation_request"]["prompt"]["text"]
            raw_sql = record["evaluation_request"]["golden_response"]["text"]
            sql = raw_sql.replace("YOUR_PROJECT_ID", project).replace("__PROJECT_ID__", project)
            if "YOUR_PROJECT_ID" in sql or "__PROJECT_ID__" in sql:
                print(
                    f"ERROR: Project placeholder remained unsubstituted in {display_name}.",
                    file=sys.stderr,
                )
                sys.exit(1)

            meta = BENCHMARK_META.get(display_name)
            if meta is None:
                meta = {
                    "part": "B",
                    "order": 100 + line_no,
                    "label": f"Extra {line_no}",
                    "title": display_name,
                    "kind": "generic",
                    "fmt": "raw",
                    "cli_limit": 5,
                    "why_tricked": "Custom benchmark query from eval_set.jsonl.",
                    "sql_rule": "Custom benchmark query from eval_set.jsonl.",
                }

            items.append(
                {
                    "display_name": display_name,
                    "question": prompt_text,
                    "sql": sql,
                    "meta": meta,
                }
            )

    if not items:
        print(f"ERROR: No benchmark items found in {eval_file}.", file=sys.stderr)
        sys.exit(1)
    return items


def run_single_query(item: dict[str, Any], project: str) -> dict[str, Any]:
    started = time.monotonic()
    cmd = [
        "bq",
        "query",
        f"--project_id={project}",
        "--use_legacy_sql=false",
        "--format=json",
        item["sql"],
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    elapsed = time.monotonic() - started
    if proc.returncode != 0:
        detail = clean_bq_error(proc.stdout, proc.stderr) or f"exit code {proc.returncode}"
        raise RuntimeError(f"[{item['display_name']}] BigQuery query failed: {detail}")

    stdout_clean = proc.stdout.strip()
    if not stdout_clean:
        raise RuntimeError(f"[{item['display_name']}] BigQuery returned empty output.")

    try:
        rows = json.loads(stdout_clean)
    except json.JSONDecodeError as exc:
        detail = clean_bq_error(proc.stdout, proc.stderr)
        raise RuntimeError(
            f"[{item['display_name']}] Failed to parse JSON output ({exc}): {detail}"
        ) from exc

    if not isinstance(rows, list) or len(rows) == 0:
        raise RuntimeError(f"[{item['display_name']}] Execute-gate failed: query returned 0 rows.")

    result = dict(item)
    result["rows"] = rows
    result["elapsed_s"] = elapsed
    return result


def execute_all(items: list[dict[str, Any]], project: str) -> list[dict[str, Any]]:
    results_by_name: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    with ThreadPoolExecutor(max_workers=5) as pool:
        future_map = {pool.submit(run_single_query, item, project): item for item in items}
        for future in as_completed(future_map):
            item = future_map[future]
            try:
                res = future.result()
                results_by_name[res["display_name"]] = res
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

    if errors:
        print("ERROR: One or more baseline queries failed:", file=sys.stderr)
        for err in sorted(errors):
            print(f"  - {err}", file=sys.stderr)
        sys.exit(1)

    ordered = [results_by_name[item["display_name"]] for item in items]
    return ordered


def split_parts(results: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    part_a = sorted(
        [r for r in results if r["meta"]["part"] == "A"],
        key=lambda r: r["meta"]["order"],
    )
    part_b = sorted(
        [r for r in results if r["meta"]["part"] != "A"],
        key=lambda r: r["meta"]["order"],
    )
    return part_a, part_b


def print_result_cli(res: dict[str, Any]) -> None:
    meta = res["meta"]
    rows = res["rows"]
    print(f"  [{meta['label']}] {res['display_name']}  ({len(rows)} row(s), {res['elapsed_s']:.1f}s)")
    print(f"       Question: {res['question']}")

    kind = meta["kind"]
    if kind == "scalar":
        val = format_value(rows[0].get(meta["value_col"]), meta["fmt"])
        print(f"       Answer:   {val}")
    elif kind == "table":
        dim_col = meta["dim_col"]
        val_col = meta["value_col"]
        fmt = meta["fmt"]
        limit = meta.get("cli_limit")
        shown_rows = rows if limit is None else rows[:limit]
        print(f"       Answer:   ({meta['dim_label']} / {meta['value_label']})")
        for idx, row in enumerate(shown_rows, 1):
            dim_val = str(row.get(dim_col, ""))
            fmt_val = format_value(row.get(val_col), fmt)
            print(f"         {idx}. {dim_val:<32} {fmt_val:>16}")
        if limit is not None and len(rows) > limit:
            remaining = len(rows) - limit
            print(f"         ... (+{remaining} more row(s) in HTML report)")
    else:
        print(f"       Answer:   {rows[0]}")

    print(f"       Why the AI gets tricked: {meta['why_tricked']}")
    print()


def print_cli_scorecard(
    project: str,
    eval_file: Path,
    part_a: list[dict[str, Any]],
    part_b: list[dict[str, Any]],
    total_elapsed: float,
    generated_at: str,
    html_paths: list[Path],
) -> None:
    total = len(part_a) + len(part_b)
    bar = "=" * 78
    thin = "-" * 78

    print(bar)
    print(f"GOLDEN BASELINE ANSWER KEY  |  Project: {project}")
    print(f"Dataset: {project}.thelook  |  Passed: {total}/{total}  |  Runtime: {total_elapsed:.1f}s")
    print(f"Eval source: {eval_file}  |  Generated: {generated_at}")
    print(bar)
    print()

    print("HOW TO USE THIS ANSWER KEY")
    print(thin)
    print("  1. Think of this as your Teacher's Answer Key: focus only on Test 1 through Test 5 below.")
    print("  2. Copy the 5 @BqJobs prompts into Google Cloud Console > Knowledge Catalog > Studio > New chat (Thinking level = Low, no Context Set).")
    print("  3. Compare each AI reply to the verified answer below; when it misses, expand Tool Calls in Studio Chat to see which rule it missed.")
    print()

    print("PART A: 5 CORE LIVE CHAT PROBES (Lab 1, Section 4)")
    print(thin)
    for res in part_a:
        print_result_cli(res)

    print("COPY-PASTE @BqJobs PROMPTS (Knowledge Catalog > Studio > New chat)")
    print(thin)
    for res in part_a:
        print(f"@BqJobs {res['question']}")
    print()

    print("OPTIONAL REFERENCE: SHORTHAND & STATUS KEY")
    print(thin)
    for code, name, predicate in SHORTHAND_ITEMS:
        print(f"  {code:<4} {name:<16} {predicate}")
    print("  ord_stat_cd: 'C'=Complete (settled), 'R'=Returned, 'X'=Cancelled, 'S'=Shipped, 'P'=Processing")
    print("  FY2025:      NRF 4-5-4 calendar (trx_dt BETWEEN '2025-02-02' AND '2026-01-31')")
    print("  Floor:       Brand rankings require HAVING SUM(sls_u_qty) >= 50")
    print()

    print("PART B: LAB 3 EXTRA QUERIES (5 additional queries used automatically in Lab 3)")
    print(thin)
    for res in part_b:
        print_result_cli(res)

    print(bar)
    if html_paths:
        paths_display = ", ".join(str(p) for p in html_paths)
        print(f"HTML scorecard written to: {paths_display}")
        print("Launch Cloud Shell Web Preview UI: make baseline-ui")
    else:
        print("HTML output skipped (--no-html).")
    print(bar)


def render_answer_html(res: dict[str, Any]) -> str:
    meta = res["meta"]
    rows = res["rows"]
    kind = meta["kind"]

    if kind == "scalar":
        val = html.escape(format_value(rows[0].get(meta["value_col"]), meta["fmt"]), quote=True)
        label = html.escape(meta["value_label"], quote=True)
        return (
            '<div class="metric-box">'
            f'<div class="metric-label">{label}</div>'
            f'<div class="metric-value">{val}</div>'
            "</div>"
        )

    if kind == "table":
        dim_col = meta["dim_col"]
        val_col = meta["value_col"]
        dim_label = html.escape(meta["dim_label"], quote=True)
        val_label = html.escape(meta["value_label"], quote=True)
        fmt = meta["fmt"]
        body_rows: list[str] = []
        for idx, row in enumerate(rows, 1):
            dim_val = html.escape(str(row.get(dim_col, "")), quote=True)
            fmt_val = html.escape(format_value(row.get(val_col), fmt), quote=True)
            body_rows.append(
                "<tr>"
                f'<td class="col-rank">{idx}</td>'
                f"<td>{dim_val}</td>"
                f'<td class="col-num">{fmt_val}</td>'
                "</tr>"
            )
        return (
            '<div class="table-wrap">'
            '<table class="data-table">'
            "<thead><tr>"
            '<th class="col-rank">#</th>'
            f"<th>{dim_label}</th>"
            f'<th class="col-num">{val_label}</th>'
            "</tr></thead>"
            f'<tbody>{"".join(body_rows)}</tbody>'
            "</table>"
            "</div>"
        )

    raw_json = html.escape(json.dumps(rows, indent=2), quote=True)
    return f'<pre class="sql-code"><code>{raw_json}</code></pre>'


def attr_escape(value: str) -> str:
    return html.escape(value, quote=True).replace("\n", "&#10;")


def render_probe_card(res: dict[str, Any], is_core: bool) -> str:
    meta = res["meta"]
    label = html.escape(meta["label"], quote=True)
    name = html.escape(res["display_name"], quote=True)
    title = html.escape(meta["title"], quote=True)
    question = html.escape(res["question"], quote=True)
    why_tricked = html.escape(meta["why_tricked"], quote=True)
    sql_rule = html.escape(meta["sql_rule"], quote=True)
    sql_escaped = html.escape(res["sql"], quote=True)
    sql_attr = attr_escape(res["sql"])
    row_count = len(res["rows"])
    elapsed = f"{res['elapsed_s']:.1f}s"

    answer_html = render_answer_html(res)

    tracker_html = ""
    prompt_box_html = ""
    if is_core:
        prompt_text = f"@BqJobs {res['question']}"
        prompt_esc = html.escape(prompt_text, quote=True)
        prompt_attr = attr_escape(prompt_text)
        tracker_html = (
            '<div class="tracker-wrap">'
            '<div class="tracker-helper">Personal grading checklist for Section 4 Studio Chat:</div>'
            f'<div class="tracker" data-probe-id="{name}" role="group" aria-label="Section 4 status for {label}">'
            '<button type="button" class="track-btn" data-status="not_run">Not run</button>'
            '<button type="button" class="track-btn" data-status="failed_expected">Failed as expected</button>'
            '<button type="button" class="track-btn" data-status="matched">Matched baseline</button>'
            "</div>"
            "</div>"
        )
        prompt_box_html = (
            '<div class="prompt-box">'
            '<div class="prompt-header">'
            '<span class="prompt-label">Knowledge Studio Prompt (New chat)</span>'
            f'<button type="button" class="btn-copy" data-copy="{prompt_attr}">Copy Prompt</button>'
            "</div>"
            f'<code class="prompt-code">{prompt_esc}</code>'
            "</div>"
        )

    return (
        f'<article class="card" data-card-id="{name}">'
        '<div class="card-top">'
        '<div class="card-id-group">'
        f'<span class="badge badge-q">{label}</span>'
        f'<span class="card-slug">{name}</span>'
        "</div>"
        f'<span class="badge badge-meta">{row_count} row(s) | {elapsed}</span>'
        "</div>"
        f'<h3 class="card-title">{title}</h3>'
        f'<p class="card-question">{question}</p>'
        f"{answer_html}"
        f'<div class="rule-box"><strong>Why the AI gets tricked:</strong> {why_tricked}</div>'
        f"{tracker_html}"
        f"{prompt_box_html}"
        '<details class="sql-details">'
        '<summary class="sql-summary">'
        "<span>Expand Gold SQL</span>"
        f'<button type="button" class="btn-copy btn-copy-sm" data-copy="{sql_attr}">Copy SQL</button>'
        "</summary>"
        f'<p class="sql-rule-note"><strong>Exact SQL rule:</strong> {sql_rule}</p>'
        f'<pre class="sql-code"><code>{sql_escaped}</code></pre>'
        "</details>"
        "</article>"
    )


def render_html_report(
    project: str,
    part_a: list[dict[str, Any]],
    part_b: list[dict[str, Any]],
    total_elapsed: float,
    generated_at: str,
) -> str:
    # TODO(security): Single-file static HTML embeds inline CSS/JS for offline
    # Cloud Shell Web Preview portability without external CDNs. All interpolated
    # values are escaped with html.escape(..., quote=True), no untrusted values
    # are injected into <script>, and client JS uses only textContent/classList.
    project_esc = html.escape(project, quote=True)
    generated_esc = html.escape(generated_at, quote=True)
    total = len(part_a) + len(part_b)

    all_prompts_text = "\n".join(f"@BqJobs {r['question']}" for r in part_a)
    all_prompts_attr = attr_escape(all_prompts_text)

    core_cards_html = "\n".join(render_probe_card(r, is_core=True) for r in part_a)
    ext_cards_html = "\n".join(render_probe_card(r, is_core=False) for r in part_b)

    shorthand_rows = "".join(
        "<tr>"
        f'<td><code class="chip">{html.escape(code, quote=True)}</code></td>'
        f"<td>{html.escape(name, quote=True)}</td>"
        f"<td><code>{html.escape(pred, quote=True)}</code></td>"
        "</tr>"
        for code, name, pred in SHORTHAND_ITEMS
    )
    status_rows = "".join(
        "<tr>"
        f'<td><code class="chip">{html.escape(code, quote=True)}</code></td>'
        f"<td>{html.escape(desc, quote=True)}</td>"
        "</tr>"
        for code, desc in STATUS_CODES
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Golden Baseline Scorecard: {project_esc}</title>
<style>
  :root {{
    --bg: #f6f8fb;
    --surface: #ffffff;
    --surface-alt: #f1f5f9;
    --border: #d8e1ec;
    --text: #16202a;
    --muted: #526274;
    --accent: #1a73e8;
    --accent-dark: #1558b0;
    --ok-bg: #e6f4ea;
    --ok-fg: #137333;
    --warn-bg: #fef7e0;
    --warn-fg: #a15c00;
    --code-bg: #0f172a;
    --code-fg: #e2e8f0;
    --radius: 10px;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }}
  .topbar {{
    position: sticky;
    top: 0;
    z-index: 20;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 24px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }}
  .topbar-title {{
    display: flex;
    flex-direction: column;
    gap: 2px;
  }}
  .topbar-title h1 {{
    margin: 0;
    font-size: 18px;
    font-weight: 700;
    letter-spacing: -0.01em;
  }}
  .topbar-meta {{
    font-size: 12.5px;
    color: var(--muted);
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
  }}
  .topbar-actions {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
  }}
  .pill {{
    display: inline-flex;
    align-items: center;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: var(--ok-bg);
    color: var(--ok-fg);
  }}
  .pill-neutral {{
    background: var(--surface-alt);
    color: var(--text);
    border: 1px solid var(--border);
  }}
  .btn-primary {{
    appearance: none;
    border: none;
    border-radius: 8px;
    background: var(--accent);
    color: #ffffff;
    font-size: 13px;
    font-weight: 600;
    padding: 9px 14px;
    cursor: pointer;
    transition: background 0.15s ease;
  }}
  .btn-primary:hover {{ background: var(--accent-dark); }}
  .btn-secondary {{
    appearance: none;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: var(--surface);
    color: var(--text);
    font-size: 12.5px;
    font-weight: 600;
    padding: 8px 12px;
    cursor: pointer;
  }}
  .btn-secondary:hover {{ background: var(--surface-alt); }}
  .btn-copy {{
    appearance: none;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--surface);
    color: var(--accent);
    font-size: 12px;
    font-weight: 600;
    padding: 5px 10px;
    cursor: pointer;
  }}
  .btn-copy:hover {{ background: #e8f0fe; }}
  .btn-copy-sm {{ padding: 3px 8px; font-size: 11.5px; }}
  main {{
    max-width: 1240px;
    margin: 0 auto;
    padding: 24px 20px 48px;
  }}
  .section-head {{
    margin: 28px 0 14px;
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    border-bottom: 2px solid var(--border);
    padding-bottom: 8px;
  }}
  .section-head:first-of-type {{ margin-top: 4px; }}
  .section-head h2 {{
    margin: 0;
    font-size: 17px;
    font-weight: 700;
  }}
  .section-sub {{
    margin: 0;
    font-size: 13px;
    color: var(--muted);
  }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
    gap: 16px;
  }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  }}
  .card-top {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .card-id-group {{
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .badge {{
    display: inline-block;
    border-radius: 6px;
    font-size: 11.5px;
    font-weight: 700;
    padding: 2px 8px;
  }}
  .badge-q {{ background: #e8f0fe; color: #174ea6; }}
  .badge-meta {{ background: var(--surface-alt); color: var(--muted); font-weight: 600; }}
  .card-slug {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 11px;
    color: var(--muted);
    opacity: 0.85;
  }}
  .card-title {{
    margin: 0;
    font-size: 15.5px;
    font-weight: 700;
  }}
  .card-question {{
    margin: -6px 0 0;
    font-size: 13.5px;
    color: var(--muted);
  }}
  .guide-box {{
    background: #eef5ff;
    border: 1px solid #bfd7fb;
    border-left: 4px solid var(--accent);
    border-radius: var(--radius);
    padding: 16px 20px;
    margin-bottom: 22px;
  }}
  .guide-box h2 {{
    margin: 0 0 10px;
    font-size: 16px;
    font-weight: 700;
    color: #174ea6;
  }}
  .guide-steps {{
    margin: 0;
    padding-left: 20px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    font-size: 13.5px;
    color: var(--text);
  }}
  .guide-steps li {{ line-height: 1.5; }}
  .guide-steps code {{
    background: rgba(255, 255, 255, 0.85);
    border: 1px solid #cdddf6;
    border-radius: 4px;
    padding: 1px 5px;
    font-size: 12.5px;
  }}
  .tracker-wrap {{
    display: flex;
    flex-direction: column;
    gap: 5px;
  }}
  .tracker-helper {{
    font-size: 11.5px;
    font-weight: 600;
    color: var(--muted);
  }}
  .tracker {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 4px;
    background: var(--surface-alt);
    padding: 4px;
    border-radius: 8px;
    border: 1px solid var(--border);
  }}
  .track-btn {{
    appearance: none;
    border: 1px solid transparent;
    border-radius: 6px;
    background: transparent;
    color: var(--muted);
    font-size: 11.5px;
    font-weight: 600;
    padding: 6px 4px;
    cursor: pointer;
    text-align: center;
  }}
  .track-btn:hover {{ background: rgba(255, 255, 255, 0.7); color: var(--text); }}
  .track-btn.active[data-status="not_run"] {{
    background: var(--surface);
    color: var(--text);
    border-color: var(--border);
  }}
  .track-btn.active[data-status="failed_expected"] {{
    background: var(--warn-bg);
    color: var(--warn-fg);
    border-color: #f4c76b;
  }}
  .track-btn.active[data-status="matched"] {{
    background: var(--ok-bg);
    color: var(--ok-fg);
    border-color: #81c995;
  }}
  .metric-box {{
    background: var(--surface-alt);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px 14px;
  }}
  .metric-label {{
    font-size: 11.5px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
  }}
  .metric-value {{
    font-size: 26px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    margin-top: 2px;
  }}
  .table-wrap {{
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: auto;
    max-height: 290px;
  }}
  .data-table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }}
  .data-table th, .data-table td {{
    padding: 7px 10px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }}
  .data-table th {{
    position: sticky;
    top: 0;
    background: var(--surface-alt);
    font-size: 11.5px;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    color: var(--muted);
  }}
  .data-table tr:last-child td {{ border-bottom: none; }}
  .col-rank {{ width: 36px; color: var(--muted); font-variant-numeric: tabular-nums; }}
  .col-num {{ text-align: right !important; font-variant-numeric: tabular-nums; font-weight: 600; }}
  .rule-box {{
    font-size: 12.5px;
    color: var(--muted);
    background: #f8fafc;
    border-left: 3px solid var(--accent);
    padding: 8px 10px;
    border-radius: 0 6px 6px 0;
  }}
  .rule-box strong {{ color: var(--text); }}
  .prompt-box {{
    background: var(--surface-alt);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 9px 11px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }}
  .prompt-header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .prompt-label {{
    font-size: 11.5px;
    font-weight: 700;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.03em;
  }}
  .prompt-code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 12.5px;
    color: var(--text);
    word-break: break-word;
  }}
  .sql-details {{
    border-top: 1px solid var(--border);
    padding-top: 8px;
    margin-top: auto;
  }}
  .sql-summary {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    cursor: pointer;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--accent);
    list-style: none;
  }}
  .sql-summary::-webkit-details-marker {{ display: none; }}
  .sql-rule-note {{
    margin: 10px 0 0;
    font-size: 12px;
    color: var(--muted);
  }}
  .sql-rule-note strong {{ color: var(--text); }}
  .sql-code {{
    margin: 8px 0 0;
    padding: 12px;
    border-radius: 8px;
    background: var(--code-bg);
    color: var(--code-fg);
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: 12px;
    overflow-x: auto;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  .section-drawer {{
    margin-top: 24px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
  }}
  .section-drawer-summary {{
    padding: 14px 18px;
    cursor: pointer;
    font-size: 14.5px;
    font-weight: 700;
    color: var(--text);
    background: var(--surface-alt);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    list-style: none;
  }}
  .section-drawer-summary::-webkit-details-marker {{ display: none; }}
  .section-drawer-summary::after {{
    content: "Show";
    font-size: 12px;
    font-weight: 600;
    color: var(--accent);
    padding: 3px 9px;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--surface);
    flex-shrink: 0;
  }}
  .section-drawer[open] > .section-drawer-summary {{
    border-bottom: 1px solid var(--border);
  }}
  .section-drawer[open] > .section-drawer-summary::after {{
    content: "Hide";
  }}
  .section-drawer-body {{
    padding: 18px;
    background: var(--bg);
  }}
  .cheat-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
    gap: 16px;
  }}
  .chip {{
    display: inline-block;
    padding: 2px 6px;
    border-radius: 4px;
    background: var(--surface-alt);
    border: 1px solid var(--border);
    font-weight: 700;
    font-size: 12px;
  }}
  .rules-list {{
    margin: 0;
    padding-left: 18px;
    font-size: 13px;
    color: var(--text);
  }}
  .rules-list li {{ margin-bottom: 6px; }}
  .toast {{
    position: fixed;
    right: 20px;
    bottom: 20px;
    background: var(--code-bg);
    color: #ffffff;
    padding: 9px 14px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.18s ease;
    z-index: 50;
  }}
  .toast.visible {{ opacity: 1; }}
</style>
</head>
<body data-project="{project_esc}">
  <header class="topbar">
    <div class="topbar-title">
      <h1>Golden Baseline Scorecard</h1>
      <div class="topbar-meta">
        <span>Project: <strong>{project_esc}</strong></span>
        <span>Dataset: <code>{project_esc}.thelook</code></span>
        <span>Generated: {generated_esc}</span>
        <span>Runtime: {total_elapsed:.1f}s</span>
      </div>
    </div>
    <div class="topbar-actions">
      <span class="pill">{total}/{total} Gold Queries Passed</span>
      <span class="pill pill-neutral" id="tracker-summary">Section 4 Tracker: 0/{len(part_a)} evaluated</span>
      <button type="button" class="btn-primary" id="copy-all-btn" data-copy="{all_prompts_attr}">Copy All 5 @BqJobs Prompts</button>
      <button type="button" class="btn-secondary" id="reset-tracker-btn">Reset Tracker</button>
    </div>
  </header>

  <main>
    <section class="guide-box" aria-label="How to Use This Answer Key">
      <h2>How to Use This Answer Key (3 Steps)</h2>
      <ol class="guide-steps">
        <li><strong>Step 1:</strong> Think of this page as your Teacher's Answer Key. Look only at the 5 bold verified answers below (<code>Test 1</code> through <code>Test 5</code>).</li>
        <li><strong>Step 2:</strong> Click <strong>Copy All 5 @BqJobs Prompts</strong>, open Google Cloud Console &gt; <strong>Knowledge Catalog &gt; Studio &gt; New chat</strong> (select your project, set Thinking level = <code>Low</code>, no Context Set), and paste them.</li>
        <li><strong>Step 3:</strong> Compare the AI's reply to each bold answer below. When the AI gives a different number or wrong brands, click <strong>Failed as expected</strong> (this is just a personal checklist saved in your browser) and expand Tool Calls in Studio Chat to see which rule it missed.</li>
      </ol>
    </section>

    <div class="section-head">
      <h2>Lab 1 Answer Key: 5 Core Live Chat Probes (Test 1 of 5 through Test 5 of 5)</h2>
      <p class="section-sub">Compare ungrounded Studio Chat replies against these 5 bold verified answers.</p>
    </div>
    <section class="grid">
      {core_cards_html}
    </section>

    <details class="section-drawer" id="drawer-cheat-sheet">
      <summary class="section-drawer-summary">Optional Reference: Shorthand &amp; Status Code Cheat Sheet (MB, WT, OW, SW)</summary>
      <div class="section-drawer-body">
        <section class="cheat-grid">
          <div class="card">
            <h3 class="card-title">Merchandising Category Shorthand</h3>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Code</th><th>Meaning</th><th>SQL Predicate</th></tr></thead>
                <tbody>{shorthand_rows}</tbody>
              </table>
            </div>
          </div>
          <div class="card">
            <h3 class="card-title">Order Status Codes (ord_stat_cd) &amp; Global Rules</h3>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Code</th><th>Rule</th></tr></thead>
                <tbody>{status_rows}</tbody>
              </table>
            </div>
            <ul class="rules-list">
              <li><strong>Fact table:</strong> Query <code>tbl_rtl_sls_pc9_dly</code>; never query <code>orders_legacy_archive_v1</code>.</li>
              <li><strong>NRF 4-5-4 FY2025:</strong> <code>trx_dt BETWEEN '2025-02-02' AND '2026-01-31'</code>.</li>
              <li><strong>Brand volume floor:</strong> Rankings require <code>HAVING SUM(sls_u_qty) &gt;= 50</code>.</li>
            </ul>
          </div>
        </section>
      </div>
    </details>

    <details class="section-drawer" id="drawer-lab3-extra">
      <summary class="section-drawer-summary">Lab 3 Extra Queries (5 additional queries used automatically in Lab 3: you can ignore these in Lab 1)</summary>
      <div class="section-drawer-body">
        <section class="grid">
          {ext_cards_html}
        </section>
      </div>
    </details>
  </main>

  <div class="toast" id="toast" role="status" aria-live="polite"></div>

<script>
(function () {{
  "use strict";

  var VALID_STATUSES = {{ not_run: true, failed_expected: true, matched: true }};
  var project = document.body.getAttribute("data-project") || "default";
  var storageKey = "kc_baseline_tracker_v1:" + project;
  var toastEl = document.getElementById("toast");
  var summaryEl = document.getElementById("tracker-summary");
  var toastTimer = null;

  function showToast(msg) {{
    if (!toastEl) {{ return; }}
    toastEl.textContent = msg;
    toastEl.classList.add("visible");
    if (toastTimer) {{ window.clearTimeout(toastTimer); }}
    toastTimer = window.setTimeout(function () {{
      toastEl.classList.remove("visible");
    }}, 1800);
  }}

  function copyText(text, triggerBtn) {{
    function markCopied() {{
      if (triggerBtn) {{
        var orig = triggerBtn.getAttribute("data-orig-label") || triggerBtn.textContent;
        triggerBtn.setAttribute("data-orig-label", orig);
        triggerBtn.textContent = "Copied";
        window.setTimeout(function () {{
          triggerBtn.textContent = orig;
        }}, 1500);
      }}
      showToast("Copied to clipboard");
    }}

    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {{
      navigator.clipboard.writeText(text).then(markCopied, function () {{
        fallbackCopy(text, markCopied);
      }});
    }} else {{
      fallbackCopy(text, markCopied);
    }}
  }}

  function fallbackCopy(text, onDone) {{
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "readonly");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {{
      document.execCommand("copy");
      onDone();
    }} catch (e) {{
      showToast("Copy unavailable in this browser");
    }} finally {{
      document.body.removeChild(ta);
    }}
  }}

  function loadState() {{
    try {{
      var raw = window.localStorage.getItem(storageKey);
      if (!raw) {{ return {{}}; }}
      var parsed = JSON.parse(raw);
      return (parsed && typeof parsed === "object") ? parsed : {{}};
    }} catch (e) {{
      return {{}};
    }}
  }}

  function saveState(state) {{
    try {{
      window.localStorage.setItem(storageKey, JSON.stringify(state));
    }} catch (e) {{
      // Storage may be disabled in private browsing; ignore gracefully.
    }}
  }}

  function applyTrackerUI(state) {{
    var trackers = document.querySelectorAll(".tracker[data-probe-id]");
    var evaluated = 0;
    var failedCount = 0;
    var matchedCount = 0;

    trackers.forEach(function (group) {{
      var probeId = group.getAttribute("data-probe-id");
      var current = state[probeId];
      if (!VALID_STATUSES[current]) {{ current = "not_run"; }}
      if (current !== "not_run") {{ evaluated += 1; }}
      if (current === "failed_expected") {{ failedCount += 1; }}
      if (current === "matched") {{ matchedCount += 1; }}

      var buttons = group.querySelectorAll(".track-btn[data-status]");
      buttons.forEach(function (btn) {{
        var st = btn.getAttribute("data-status");
        var isActive = (st === current);
        btn.classList.toggle("active", isActive);
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
      }});
    }});

    if (summaryEl) {{
      summaryEl.textContent =
        "Section 4 Tracker: " + evaluated + "/" + trackers.length +
        " evaluated (" + failedCount + " failed, " + matchedCount + " matched)";
    }}
  }}

  var state = loadState();
  applyTrackerUI(state);

  document.addEventListener("click", function (ev) {{
    var copyBtn = ev.target.closest("[data-copy]");
    if (copyBtn) {{
      ev.preventDefault();
      ev.stopPropagation();
      var payload = copyBtn.getAttribute("data-copy") || "";
      copyText(payload, copyBtn);
      return;
    }}

    var trackBtn = ev.target.closest(".track-btn[data-status]");
    if (trackBtn) {{
      var group = trackBtn.closest(".tracker[data-probe-id]");
      if (!group) {{ return; }}
      var probeId = group.getAttribute("data-probe-id");
      var status = trackBtn.getAttribute("data-status");
      if (!probeId || !VALID_STATUSES[status]) {{ return; }}
      state[probeId] = status;
      saveState(state);
      applyTrackerUI(state);
    }}
  }});

  var resetBtn = document.getElementById("reset-tracker-btn");
  if (resetBtn) {{
    resetBtn.addEventListener("click", function () {{
      state = {{}};
      saveState(state);
      applyTrackerUI(state);
      showToast("Tracker reset");
    }});
  }}
}})();
</script>
</body>
</html>
"""


def write_html_outputs(html_content: str, html_out: Path) -> list[Path]:
    html_out.parent.mkdir(parents=True, exist_ok=True)
    html_out.write_text(html_content, encoding="utf-8")
    written = [html_out]

    index_path = html_out.parent / "index.html"
    if index_path.resolve() != html_out.resolve():
        index_path.write_text(html_content, encoding="utf-8")
        written.append(index_path)

    return written


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Execute all 10 Golden Baseline SQL queries and render CLI + HTML scorecards."
    )
    parser.add_argument(
        "--eval-file",
        default="eval/eval_set.jsonl",
        help="Path to the JSONL evaluation set (default: eval/eval_set.jsonl).",
    )
    parser.add_argument(
        "--project",
        required=True,
        help="Target GCP project ID containing the 'thelook' BigQuery dataset.",
    )
    parser.add_argument(
        "--html-out",
        default="out/baseline_report.html",
        help="Output path for the HTML scorecard (default: out/baseline_report.html).",
    )
    parser.add_argument(
        "--no-html",
        action="store_true",
        help="Skip generating the HTML scorecard files.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    project = (args.project or "").strip()
    eval_file = Path(args.eval_file)

    check_preflight(project)
    items = load_eval_items(eval_file, project)

    started = time.monotonic()
    results = execute_all(items, project)
    total_elapsed = time.monotonic() - started
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    part_a, part_b = split_parts(results)

    html_paths: list[Path] = []
    if not args.no_html:
        html_content = render_html_report(project, part_a, part_b, total_elapsed, generated_at)
        html_paths = write_html_outputs(html_content, Path(args.html_out))

    print_cli_scorecard(
        project=project,
        eval_file=eval_file,
        part_a=part_a,
        part_b=part_b,
        total_elapsed=total_elapsed,
        generated_at=generated_at,
        html_paths=html_paths,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
