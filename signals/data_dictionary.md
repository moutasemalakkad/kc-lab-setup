# thelook: Enterprise Retail & ERP Analytics Dictionary

## 1. Table Routing & Grain Rules
- **PRIMARY FACT TABLE**: Always query `tbl_rtl_sls_pc9_dly` for revenue, margin, AUR, return rate, fulfillment, and category questions.
- **GRAIN**: One row per order line item (`ln_itm_id`), representing `1` unit (`sls_u_qty = 1`).
- **DEPRECATED DECOY**: Never query `orders_legacy_archive_v1` (stale pre-2022 warehouse migration copy).
- **CUSTOMER DIMENSION**: Join `tbl_rtl_sls_pc9_dly.cust_id = users.id` for customer country, state, and traffic source.

## 2. Column & Status Codes (`tbl_rtl_sls_pc9_dly`)
| Column | Data Type | Business Meaning & Rules |
|---|---|---|
| `ln_itm_id` | `INT64` | Primary key: unique ERP order line-item identifier |
| `ord_id` | `INT64` | Parent order identifier |
| `cust_id` | `INT64` | Foreign key to `users.id` |
| `pc9_style_id` | `INT64` | Foreign key to `products.id` |
| `trx_dt` | `DATE` | Order creation date (`DATE(created_at)`) |
| `fulf_days` | `INT64` | Days from order creation to delivery; valid only when `ord_stat_cd = 'C'` |
| `ord_stat_cd` | `STRING` | `'C'` = Complete (settled), `'R'` = Returned, `'X'` = Cancelled, `'S'` = Shipped (unsettled), `'P'` = Processing |
| `sls_u_qty` | `INT64` | Units sold (`1` per line item) |
| `grs_rev_usd` | `FLOAT64` | Gross selling price in USD |
| `unit_cogs_usd` | `FLOAT64` | Product landed cost (COGS) in USD |
| `dept_nm` | `STRING` | Department name (`'Men'`, `'Women'`) |
| `prod_cat_desc` | `STRING` | Product category description |
| `brand_nm` | `STRING` | Brand name |

## 3. Merchandising Category Shorthand
- **MB (Men's Bottoms)**: `dept_nm = 'Men' AND prod_cat_desc IN ('Jeans', 'Pants', 'Shorts')`
- **WT (Women's Tops)**: `dept_nm = 'Women' AND prod_cat_desc IN ('Tops & Tees', 'Sweaters')`
- **OW (Outerwear)**: `prod_cat_desc = 'Outerwear & Coats'`
- **SW (Swimwear)**: `prod_cat_desc = 'Swim'`

## 4. Certified KPI Formulas & Query Conventions
1. **Net Revenue (USD)**: `SUM(grs_rev_usd)` filtered to `WHERE ord_stat_cd = 'C'`
2. **Average Unit Retail (AUR)**: `SUM(grs_rev_usd) / SUM(sls_u_qty)` filtered to `WHERE ord_stat_cd = 'C'`
3. **Realized Gross Margin (USD)**: `SUM(grs_rev_usd - unit_cogs_usd)` filtered to `WHERE ord_stat_cd = 'C'`
4. **Realized Gross Margin %**: `SAFE_DIVIDE(SUM(grs_rev_usd - unit_cogs_usd), SUM(grs_rev_usd)) * 100` filtered to `WHERE ord_stat_cd = 'C'`
5. **Net Return Rate %**: `COUNTIF(ord_stat_cd = 'R') * 100.0 / COUNTIF(ord_stat_cd IN ('C', 'R'))` filtered to `WHERE ord_stat_cd IN ('C', 'R')`. Never include `'X'` (Cancelled), `'S'`, or `'P'`.
6. **Brand Ranking Minimum-Volume Floor**: Any brand ranking by AUR, Realized Gross Margin %, or Net Return Rate % MUST enforce `HAVING SUM(sls_u_qty) >= 50` to eliminate small-sample noise.
7. **Fiscal Year (NRF 4-5-4 retail calendar)**: The fiscal year is NOT the calendar year. **FY2025 runs `trx_dt BETWEEN '2025-02-02' AND '2026-01-31'`.** Any question naming a fiscal year (`FY2025`, `fiscal 2025`) MUST use these dates. Using `EXTRACT(YEAR FROM trx_dt) = 2025` is wrong and silently returns a different number.
8. **Fulfillment Time**: `AVG(fulf_days)` filtered to `WHERE ord_stat_cd = 'C'`. `fulf_days` is only populated for settled orders; averaging it without the filter mixes in nulls and unsettled rows.
