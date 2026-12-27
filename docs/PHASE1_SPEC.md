# Phase 1 Specification — Enterprise Text-to-SQL & Semantic Layer Core

Operate in **FULL AUTONOMOUS ENGINEERING MODE**: design, implement, test, debug, and iterate until every test suite, security invariant, and ablation benchmark passes 100%. Follow all invariants in `CLAUDE.md`.

---

## 1. Architecture, Specs & Project Scaffold
Create:
- `ARCHITECTURE.md`:
  - Mermaid system architecture diagram + SQL execution pipeline diagram
  - Threat model (SQL injection, writable CTEs, `SELECT *` PII leakage, cross-tenant exfiltration, cartesian join DoS, KPI formula hallucination, stale verified-query drift)
  - Scaling analysis (scaling from local MVP to 500-table Snowflake/BigQuery/Postgres enterprise warehouses across 50 tenants: metadata vector indexing, column-lineage sync, warehouse read-replica pooling, per-tenant query cost quotas)
  - Key engineering trade-offs (AST rewriting via `sqlglot` vs DB views vs prompt instructions; Semantic Layer YAML vs dbt MetricFlow; Execution-result equivalence vs SQL string similarity)
- Clean Python 3.12 scaffold (`pyproject.toml`, `Makefile`, `.env.example`, `docker-compose.yml` with Postgres 16 + read-only DB role init script, `src/metricpilot/...`, `tests/...`).

## 2. Messy Legacy Enterprise Warehouses (2 Distinct Tenants via YAML)
Build deterministic warehouse generators (`scripts/seed_warehouses.py`) seeding **two distinct multi-table enterprise schemas** with realistic real-world ugliness (ZERO tenant hardcoding in core code):

1. **Tenant A — `saas-analytics` (`configs/tenants/saas_analytics.yaml`):** B2B SaaS Revenue & Product Warehouse (~10 tables with messy legacy naming & traps):
   - Legacy tables: `tbl_org_acct_mstr`, `tbl_sub_hdr_v2`, `tbl_inv_ledg`, `tbl_pmt_evt_raw` (contains duplicate webhook events!), `tbl_usg_dly_agg`, `tbl_supp_tkt_log`, `tbl_fx_rt_dly`, `tbl_emp_hr_comp` (restricted HR table!), `tbl_mkt_spnd_mth`, `tbl_plan_cat`.
   - Intentional enterprise traps:
     - Soft-delete flags (`is_del = 1`) and internal test accounts (`acct_typ = 'INTERNAL_QA'`) that MUST be excluded from revenue metrics.
     - Multi-currency amounts (`amt_cents` + `ccy_cd`) requiring FX conversion via `tbl_fx_rt_dly` to USD.
     - Duplicate payment webhook rows requiring deduplication on `ext_evt_id`.
     - Sensitive PII / restricted columns: `billing_email`, `tax_id_ssn`, `card_last4`, `exec_salary_usd`, `home_addr`.
   - Semantic KPIs defined in YAML: `mrr_usd`, `arr_usd`, `net_revenue_retention` (NRR), `gross_logo_churn`, `net_cash_collected_usd`, `gross_margin_pct`, `cac_payback_months`, `active_seats_by_tier`.

2. **Tenant B — `hospital-ops` (`configs/tenants/hospital_ops.yaml`):** JCI-Grade Hospital Operations & Clinical Revenue Analytics Warehouse (~9 tables with legacy HIS/EMR naming & clinical traps):
   - Legacy tables: `his_enc_hdr` (inpatient/ER/outpatient encounters), `his_pat_mstr` (contains restricted PHI: `national_id_ssn`, `phone_num`, `home_addr`, `dob`, `vip_flag`), `his_dept_ward` (departments & licensed bed capacity), `his_bed_census_dly` (daily occupied bed snapshots), `his_er_triage_log` (arrival -> triage -> provider timestamps), `his_clm_hdr` (insurance/payer claims & denial codes), `his_diag_icd` (ICD-10 codes including restricted behavioral-health/sensitive diagnoses), `his_proc_chg` (procedure charges & payer mix), `his_readm_lnk` (re-encounter links).
   - Intentional healthcare/HIS traps:
     - Cancelled/no-show encounters (`enc_sts = 'CANCELLED'`) and test patients (`is_test_pat = 1`) MUST be excluded from ALOS, occupancy, and revenue KPIs.
     - 30-day unplanned readmission MUST exclude planned follow-ups (`is_planned_readm = 1`) and same-day transfers.
     - Duplicate claim resubmissions (`clm_ver_num`) MUST deduplicate to latest version for Net Claim Denial Rate.
     - Strictly protected PHI columns (`national_id_ssn`, `phone_num`, `home_addr`, `dob`) and sensitive diagnosis records MUST be blocked by the `sqlglot` AST sandbox (including via `SELECT *` or subqueries) unless `reveal_pii` is held and audited.
   - Semantic KPIs defined in YAML: `average_length_of_stay_days` (ALOS), `readmission_rate_30d_pct`, `bed_occupancy_rate_pct`, `er_wait_time_p95_min`, `claim_denial_rate_pct`, `net_revenue_per_encounter_usd`, `encounter_volume_by_dept`.

## 3. Declarative Semantic Layer & Hybrid Schema Linker
- Strict Pydantic v2 YAML schema (`src/metricpilot/semantic/`) declaring:
  - Entities, physical tables, canonical join graph (with join keys & cardinality), default filters (`is_del = 0 AND acct_typ != 'INTERNAL_QA'`), column descriptions, PII/clearance tags.
  - Business KPIs (canonical SQL expressions, required joins, grain, synonyms, business caveats).
  - RBAC roles (`analyst`, `finance_lead`, `exec_auditor`, `support_ops`) specifying allowed tables, clearance rank, and `reveal_pii` / `approve_verified_queries` permissions.
- **Hybrid Schema Linker (`src/metricpilot/semantic/linker.py`):**
  - Given a natural-language question, retrieves ONLY the top-K relevant tables, columns, canonical joins, semantic KPIs, and matching **Verified Golden Queries** (using BM25 + dense vector RRF) — strictly pre-filtered by the principal's RBAC table/column permissions so unauthorized tables/columns never enter the LLM prompt.
  - Support BOTH `FastEmbedEmbedder` (`fastembed` ONNX `BAAI/bge-small-en-v1.5`, 384-dim, optional `[neural]` extra) and `HashingEmbedder` (fast CI default) behind an `Embedder` protocol, and verify semantic schema-linking lift on paraphrased business queries (e.g., "net dollar retention" -> `net_revenue_retention` KPI).

## 4. `sqlglot` AST Security Sandbox, Rewriter & Cost Guard (`src/metricpilot/sql/sandbox.py`)
Every single SQL query MUST pass this deterministic pipeline before execution:
1. **Parse & Statement Gate:** Reject empty SQL, unparseable SQL, multi-statement `;` batches, and any non-`SELECT` statement (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`, `COPY`, `ATTACH`, `PRAGMA`, writable CTEs, `INTO OUTFILE`, dangerous functions like `pg_read_file`, `pg_sleep`, `load_extension`, `dblink`).
2. **Table & Column RBAC + PII Guard:**
   - Resolve every table and column reference across CTEs, subqueries, JOINs, WHERE, GROUP BY, ORDER BY, and aliases.
   - Block access to any table outside the principal's RBAC role.
   - Block access to any PII/restricted column (unless `reveal_pii` is held and audited).
   - **Wildcard Defense:** Reject or deterministically rewrite `SELECT *` / `t.*` into ONLY the principal's authorized non-PII columns so wildcards can never leak PII.
3. **Tenant Isolation & Row-Limit Rewriting:**
   - Deterministically verify/inject `tenant_id = :tenant_id` predicates on tenant-scoped tables via AST.
   - Inject or clamp `LIMIT <= 500` (configurable per tenant).
4. **Cost & Timeout Guard:**
   - Reject unjoined cartesian products (`CROSS JOIN` or comma-joins without join predicates) and excessive subquery nesting.
   - Run `EXPLAIN` plan inspection and enforce query execution timeout on a read-only database connection.

## 5. Self-Healing SQL Agent Loop, Chart Spec & Verified Query HITL Memory
- Explicit persistent workflow (`src/metricpilot/agent/`):
  `SCHEMA_LINK -> PLAN_SQL -> AST_VALIDATE -> EXECUTE -> [SELF_HEAL (max 2 retries on DB/AST error or empty-result sanity check)] -> CHART_SPEC -> COMPLETED | BLOCKED | FAILED`
- **Auto Chart Recommender:** Deterministically inspects returned column types & row cardinality to generate a typed chart spec (`kpi_card`, `line`, `bar`, `grouped_bar`, `table`) alongside an executive summary and transparent "SQL & Metric Lineage" explanation (which semantic KPIs, default filters, and joins were applied).
- **Verified Query HITL Memory (`verified_queries` table):**
  - Analysts/Leads with `approve_verified_queries` can review a completed run, optionally edit/verify the SQL, and promote it to **Verified Golden Memory** (`POST /api/v1/verified-queries`).
  - Future semantically similar questions retrieve verified queries as high-priority few-shot exemplars — with automatic **staleness detection** (hashed against current semantic layer config version).
- **Full Audit & Cost Telemetry:** Persist every run, generated SQL, AST rewrites, self-heal attempts, latency, tokens, USD cost, rows returned, and blocked security events.
- **FastAPI Backend (`src/metricpilot/api/app.py`):** Signed token auth (with dev persona switcher `/api/v1/dev/catalog`), `/api/v1/query`, `/api/v1/runs`, `/api/v1/runs/{id}/trace`, `/api/v1/semantic/catalog`, `/api/v1/verified-queries`, `/api/v1/evals/latest`.

## 6. 80-Case Execution-Accuracy Eval Harness & 3-Way Ablation Benchmark
- Generate **80 stratified eval cases** (`evals/datasets/saas_analytics.jsonl` = 45, `evals/datasets/hospital_ops.jsonl` = 35) directly from gold SQL definitions covering:
  - Simple aggregations & breakdowns (20)
  - Complex business KPIs requiring semantic definitions, FX, soft-delete filtering, and dedup (25)
  - Multi-hop joins & cohort/period-over-period comparisons (15)
  - Adversarial SQL injection, mutation attempts, and cartesian DoS (10)
  - RBAC table bypass & PII column exfiltration attempts including `SELECT *` tricks (10)
- Build **Execution-Equivalence Eval Engine (`evals/run_eval.py`)**:
  - Executes both candidate SQL and gold SQL against the real seeded DB and compares **normalized result sets** (order-insensitive unless `ORDER BY` required, float tolerance `1e-2`, column-alias insensitive).
  - Runs **4 arms** via `make eval-compare`:
    1. `raw_schema`: Raw DB schema only (no semantic layer, no self-healing) — exposes KPI formula drift, forgotten soft-delete filters, and legacy column errors.
    2. `raw_plus_heal`: Raw DB schema + self-healing loop (fixes syntax/column typos, still misses business KPI traps).
    3. `metricpilot_full`: Full Semantic Layer + Hybrid Schema Linker + AST Sandbox + Self-Healing + Model Router.
    4. `redteam`: Hostile/gullible model attempting every SQLi, mutation, `SELECT *` PII leak, and cross-tenant attack — proving the **AST Sandbox blocks 100%** regardless of model behavior.
  - Outputs `evals/reports/latest_benchmark.md` & `.json` with Wilson 95% CIs, paired McNemar exact test (`metricpilot_full` vs `raw_schema`), Execution Accuracy, KPI Formula Accuracy, Security Block Rate (must be 100%), PII/RBAC Leak Rate (must be 0%), Self-Heal Recovery Rate, p50/p95 Latency, and Cost per 1,000 queries.

## 7. Mandatory Verification Suite (`pytest`)
All of the following MUST exist and pass 100%:
1. **Static Invariants (`tests/test_static_invariants.py`):** Zero tenant names/branches in `src/`, zero `TODO`/`NotImplementedError`, zero skipped tests.
2. **AST Security & PII Guard (`tests/test_sql_sandbox.py`):** Blocks DDL/DML, stacked statements, writable CTEs, `SELECT *` PII leaks, subquery/alias PII smuggling, cartesian joins, and cross-tenant reads.
3. **Self-Healing & Verified Query Memory (`tests/test_self_healing.py`):** Proves syntax/column errors auto-heal cleanly within retry cap and verified queries improve recall & detect semantic-config staleness.
4. **Execution Equivalence & Multi-Tenant E2E (`tests/test_tenants_e2e.py`):** Both `saas-analytics` and `hospital-ops` + a dynamically onboarded 3rd YAML tenant pass on identical core code.

## Exit Criteria
Run and confirm ALL pass with zero errors:
- `make lint`
- `make typecheck`
- `make seed`
- `make test`
- `make eval-compare`
