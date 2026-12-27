# CLAUDE.md — MetricPilot Engineering Rules & Invariants

## Mission
We are building **MetricPilot**, a production-grade, multi-tenant **Enterprise Text-to-SQL & Semantic-Layer Data Copilot** designed to complement an operational agent platform by mastering **structured enterprise data** — the exact domain tested in Forward Deployed Engineer (FDE) and AI Engineer interviews (messy legacy schemas, semantic KPI governance, SQL AST sandboxing, self-healing query execution, verified-query HITL memory, and execution-accuracy ablation evals).

## Core Premise
*The LLM translates intent into SQL; the Semantic Layer defines truth, and the SQL AST Sandbox enforces safety.*

## Tech Stack
- **Backend:** Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async) / DuckDB or PostgreSQL (with SQLite/DuckDB offline CI mode AND full PostgreSQL mode via `docker-compose.yml` so `pytest` runs 100% deterministically offline with zero Docker required).
- **SQL Parsing & Rewriting:** `sqlglot` — EVERY generated SQL statement MUST be parsed into an AST, validated, rewritten (tenant predicate + `LIMIT` injection), and checked for PII/RBAC column access BEFORE execution. Never rely on regexes or prompts alone to block dangerous SQL.
- **LLM Layer:** Provider-agnostic client supporting Anthropic, OpenAI, Gemini, and a high-fidelity deterministic `MockLLM` (`LLM_PROVIDER=mock`) that realistically models **Raw Schema vs. Self-Healing vs. Semantic Layer** behavior so our 3-way ablation benchmark and red-team suites run deterministically offline while remaining 1-env-var switchable to live models.
- **Embeddings for Schema Linking:** Support real local ONNX embeddings (`fastembed`, `BAAI/bge-small-en-v1.5`, 384-dim) via `pip install -e ".[dev,neural]"` (`EMBEDDER_PROVIDER=fastembed`) alongside a deterministic `HashingEmbedder` (`EMBEDDER_PROVIDER=hashing`) for fast zero-download CI tests. Never present hashing-only retrieval or MockLLM-only evals as live-AI proof — always distinguish control-plane verification from live-model benchmarks honestly.
- **Frontend (Phase 2):** Next.js (App Router, TypeScript, Tailwind CSS) BI Copilot & Observability Dashboard in `/web` with interactive charts, live SQL + AST guard badges, Semantic Catalog viewer, Verified Query HITL workflow, and Eval Ablation charts.
- **Tooling:** `pytest`, `pytest-asyncio`, `httpx`, `ruff`, `mypy`, `docker-compose.yml`, GitHub Actions (CI + `ghcr.io` CD).

## Non-Negotiable Engineering & Security Invariants
1. **AST-Enforced Read-Only Sandbox:** Only `SELECT` / `WITH ... SELECT` queries are permitted. Any DDL/DML (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `COPY`, `ATTACH`, `PRAGMA`, stacked `;` statements, writable CTEs, or dangerous system functions) MUST be rejected by `sqlglot` AST inspection before touching the database.
2. **Column-Level RBAC & PII Blocking (No `SELECT *` Bypass):**
   - Restricted/PII columns (e.g., `ssn_hash`, `card_last4`, `home_addr`, `exec_comp_usd`, `customer_email`) declared in the tenant's Semantic Layer MUST be blocked at AST validation time unless the acting principal holds the required clearance/permission.
   - `SELECT *` (or `table.*`) MUST either be rejected or deterministically expanded via AST to ONLY the principal's authorized non-PII columns — never leaking restricted columns via wildcards or subqueries.
3. **Mandatory Tenant Isolation via AST Rewriting:** Every table scan in an executed query MUST be scoped to the authenticated principal's `tenant_id` (enforced by AST predicate injection and/or tenant-isolated connection/schema), with `cross_tenant_leak_rate == 0.0%`.
4. **Query Cost & Timeout Guardrails:** Every query executes on a **read-only DB role/connection**, has a hard AST-injected `LIMIT` ceiling (default 500 rows), a statement timeout, and an `EXPLAIN` / structural cost guard blocking unindexed cross-joins / cartesian explosions.
5. **Zero Core Tenant Hardcoding:** Core modules (`src/metricpilot/core/`, `src/metricpilot/semantic/`, `src/metricpilot/sql/`, `src/metricpilot/agent/`) MUST NEVER contain tenant names (`saas-analytics`, `hospital-ops`, etc.) or tenant literal branches. Mechanically enforced by `tests/test_static_invariants.py`.
6. **Execution-Based Evals (Not Brittle String Match):** Eval accuracy MUST compare **actual normalized SQL execution result sets** (row/column/numeric tolerance equivalence) against gold SQL queries executed on the real seeded warehouse.
7. **No Stubs / No Weakened Tests:** Never leave `TODO`, `NotImplementedError`, skipped tests, or weakened red-team assertions. Fix root causes in core code.

## Specification Roadmap
- **Phase 1 Spec:** `docs/PHASE1_SPEC.md` — Architecture, Messy 18-Table Legacy Warehouse (2 YAML Tenants), Declarative Semantic Layer, `sqlglot` AST Sandbox & Cost Guard, Schema Linking + Self-Healing SQL Loop + Verified Query HITL Memory, and 80-Case 3-Way Ablation Eval Harness.
- **Phase 2 Spec:** `docs/PHASE2_SPEC.md` — Next.js BI Copilot Dashboard (Chat + Charts + AST Inspector + Semantic Catalog + Verified Query HITL + Eval Ablation Dashboard), 25+ SQL Red-Team & Chaos Tests, Full CI/CD (including `ghcr.io` Docker image publish), Screenshots, Executive Case Study `README.md`, and Demo/Interview Kit.

## Standard Verification Commands (keep working in `Makefile`)
- `make lint` — `ruff check .` & `ruff format --check .`
- `make typecheck` — `mypy`
- `make test` — full `pytest` suite
- `make seed` — build & seed messy legacy warehouses for both tenants
- `make eval-compare` — run 3-way ablation (`raw_schema` vs `raw_plus_heal` vs `metricpilot_full` + `redteam`) and write `evals/reports/latest_benchmark.md` & `.json`
