#!/usr/bin/env python3
"""Run all 10 Golden Baseline SQL queries and print a compact terminal Answer Key.

Pure Python standard library implementation (no pip dependencies). Keeps
eval/eval_set.jsonl untouched on disk and substitutes project placeholders in
memory.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any


PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{1,62}$")

BENCHMARK_META: dict[str, dict[str, Any]] = {
    # Part A: 5 Core Lab 1 Live Chat Tests
    "01-net-rev-2025": {
        "part": "A",
        "order": 1,
        "label": "Test 1 of 5",
        "title": "FY2025 Net Revenue",
        "kind": "scalar",
        "value_col": "net_revenue",
        "fmt": "usd",
        "why_fails": (
            "The AI does not know that 'C' means completed orders (so it sums "
            "cancelled and returned orders ~4x too high) or that our fiscal year "
            "runs Feb 2 to Jan 31."
        ),
    },
    "02-mb-aur": {
        "part": "A",
        "order": 2,
        "label": "Test 2 of 5",
        "title": "MB Average Unit Retail (AUR)",
        "kind": "scalar",
        "value_col": "aur",
        "fmt": "usd",
        "why_fails": (
            "The shorthand 'MB' (Men's Bottoms: Jeans, Pants, Shorts) does not "
            "exist in the table, so the AI filters for 'MB' literally and gets NULL."
        ),
    },
    "03-wt-gm-pct": {
        "part": "A",
        "order": 3,
        "label": "Test 3 of 5",
        "title": "WT Realized Gross Margin %",
        "kind": "scalar",
        "value_col": "gm_pct",
        "fmt": "pct",
        "why_fails": (
            "The shorthand 'WT' (Women's Tops: Tops & Tees, Sweaters) is not in "
            "the schema, and the AI does not know which status code counts as "
            "realized sales."
        ),
    },
    "05-top5-return-rate": {
        "part": "A",
        "order": 4,
        "label": "Test 4 of 5",
        "title": "Top 5 Brands by Net Return Rate",
        "kind": "table",
        "dim_col": "brand_nm",
        "value_col": "return_rate_pct",
        "fmt": "pct",
        "why_fails": (
            "The AI includes cancelled orders in the denominator or ranks tiny "
            "2-item brands instead of enforcing the 50-unit minimum."
        ),
    },
    "06-top5-aur": {
        "part": "A",
        "order": 5,
        "label": "Test 5 of 5",
        "title": "Top 5 Brands by AUR",
        "kind": "table",
        "dim_col": "brand_nm",
        "value_col": "aur",
        "fmt": "usd",
        "why_fails": (
            "Without the 50-unit minimum volume rule, a boutique brand that sold "
            "1 or 2 expensive items wins #1."
        ),
    },
    # Part B: 5 Extended Lab 3 Enrichment Benchmarks
    "04-ow-net-rev-by-dept": {
        "part": "B",
        "order": 1,
        "label": "Extra 1 of 5",
        "title": "OW Net Revenue by Department",
        "kind": "table",
        "dim_col": "dept_nm",
        "value_col": "net_revenue",
        "fmt": "usd",
        "why_fails": (
            "The shorthand 'OW' (Outerwear & Coats) is not in the table, and "
            "summing all order statuses inflates revenue with cancelled and "
            "returned orders."
        ),
    },
    "07-fulfillment-by-country": {
        "part": "B",
        "order": 2,
        "label": "Extra 2 of 5",
        "title": "Average Fulfillment Time by Country",
        "kind": "table",
        "dim_col": "country",
        "value_col": "avg_fulf_days",
        "fmt": "days",
        "why_fails": (
            "Averaging delivery days across all order statuses mixes in "
            "incomplete orders instead of measuring completed deliveries only."
        ),
    },
    "08-active-customers-2025": {
        "part": "B",
        "order": 3,
        "label": "Extra 3 of 5",
        "title": "FY2025 Active Customers by Country",
        "kind": "table",
        "dim_col": "country",
        "value_col": "active_customers",
        "fmt": "int",
        "why_fails": (
            "The AI counts customers from calendar year 2025 or includes "
            "cancelled orders instead of completed orders in our Feb 2 to Jan 31 "
            "fiscal year."
        ),
    },
    "09-sw-gross-margin": {
        "part": "B",
        "order": 4,
        "label": "Extra 4 of 5",
        "title": "SW Realized Gross Margin (USD)",
        "kind": "scalar",
        "value_col": "gross_margin_usd",
        "fmt": "usd",
        "why_fails": (
            "The shorthand 'SW' (Swim) is not stored in the table, and counting "
            "unsettled orders distorts realized gross margin."
        ),
    },
    "10-top5-gm-pct": {
        "part": "B",
        "order": 5,
        "label": "Extra 5 of 5",
        "title": "Top 5 Brands by Realized Gross Margin %",
        "kind": "table",
        "dim_col": "brand_nm",
        "value_col": "gm_pct",
        "fmt": "pct",
        "why_fails": (
            "Without excluding unsettled orders and enforcing the 50-unit "
            "minimum volume rule, tiny brands with only a few sales dominate the "
            "top 5."
        ),
    },
}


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
                    "why_fails": "Custom benchmark query from eval_set.jsonl.",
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

    return [results_by_name[item["display_name"]] for item in items]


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
    print(f"[{meta['label']}] {meta['title']} ({res['display_name']})")
    print(f"  Question:         {res['question']}")

    kind = meta["kind"]
    if kind == "scalar":
        val = format_value(rows[0].get(meta["value_col"]), meta["fmt"])
        print(f"  Verified Answer:  {val}")
    elif kind == "table":
        dim_col = meta["dim_col"]
        val_col = meta["value_col"]
        fmt = meta["fmt"]
        print("  Verified Answer:")
        for idx, row in enumerate(rows, 1):
            dim_val = str(row.get(dim_col, ""))
            fmt_val = format_value(row.get(val_col), fmt)
            print(f"    {idx}. {dim_val:<34} {fmt_val:>14}")
    else:
        print(f"  Verified Answer:  {rows[0]}")

    print(f"  Why the AI fails: {meta['why_fails']}")
    print()


def print_cli_summary(
    project: str,
    part_a: list[dict[str, Any]],
    part_b: list[dict[str, Any]],
    total_elapsed: float,
    show_all: bool,
) -> None:
    total = len(part_a) + len(part_b)
    bar = "=" * 78
    thin = "-" * 78

    print(bar)
    print(f"GOLDEN BASELINE ANSWER KEY  |  Project: {project}  |  {total}/{total} verified ({total_elapsed:.1f}s)")
    print(bar)
    print()

    for res in part_a:
        print_result_cli(res)

    if show_all:
        print("EXTENDED LAB 3 QUERIES (Extra 1 of 5 through Extra 5 of 5)")
        print(thin)
        print()
        for res in part_b:
            print_result_cli(res)
        print(bar)
    else:
        print(thin)
        print(
            f"Plus {len(part_b)} extended Lab 3 queries verified OK ({total}/{total} total). "
            "Run 'make baseline ARGS=--all' to print them."
        )
        print(bar)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Execute all 10 Golden Baseline SQL queries and print a compact terminal Answer Key."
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
        "--all",
        action="store_true",
        help="Also print the 5 extended Lab 3 queries (Extra 1 of 5 through Extra 5 of 5).",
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

    part_a, part_b = split_parts(results)
    print_cli_summary(
        project=project,
        part_a=part_a,
        part_b=part_b,
        total_elapsed=total_elapsed,
        show_all=args.all,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
