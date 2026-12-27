# Phase 2 Specification — BI Copilot Dashboard, SQL Red-Team Chaos Suite, Full CI/CD & Case Study

Read `CLAUDE.md`, `ARCHITECTURE.md`, and inspect the entire repository built in Phase 1. Operate in **FULL AUTONOMOUS ENGINEERING MODE** until every test, red-team attack, Next.js build, CI/CD workflow, and portfolio screenshot passes 100%.

---

## 1. Next.js BI Copilot & Observability Dashboard (`/web`)
Build a sharp, craft-grade Next.js (App Router, TypeScript, Tailwind CSS) BI Copilot connected to FastAPI (`NEXT_PUBLIC_API_URL`, defaulting to `http://localhost:8000`) with **4 views**.

**Anti-AI-Slop Design Standard (inspired by `unslop-anything` — monochrome / editorial tool craft, NOT generic AI card-soup):**
- **No card-in-card nesting or rounded-box soup:** Use flat canvas surfaces, crisp 1px structural hairlines, generous whitespace, and clear typographic hierarchy (like Linear / Palantir Foundry / Stripe Workbench) — richness belongs in the data, SQL, and charts, not decorative chrome.
- **No tracked ALL-CAPS micro-labels** (`COST`, `LATENCY`): use calm sentence-case labels with tabular numerals (`tabular-nums`) for all numbers, latencies, percentages, and USD amounts.
- **No badge/pill spam:** Never repeat the same tenant chip or status dot on every list row; reserve color strictly for semantic state (blocked security event, failed query, active delta) and avoid generic default Tailwind blue `#2563eb` buttons + purple gradients.
- **Real UX states:** Graceful loading skeletons with zero layout shift, actionable API error banners with a **Retry** button, clear empty states, and clean keyboard focus navigation.

Views:
1. **Ask Data Copilot (`/copilot`):**
   - Dynamic Tenant (`saas-analytics` / `hospital-ops`) & Persona/Role switcher fetched from `/api/v1/dev/catalog`.
   - One-click preset questions demonstrating: *Hospital 30-Day Readmission & ALOS by Department (JCI KPIs)*, *Blocked Patient PHI Exfiltration (`SELECT * FROM his_pat_mstr`)*, *SaaS NRR / ARR with FX & soft-delete governance*, *Self-healing SQL repair*, and *Blocked SQL Injection / `DROP TABLE` / Writable CTE*.
   - Also run the locally installed `unslop-anything` skill (`~/.agents/skills/unslop-anything`, `style monochrome` + `treat`) on `web/` and drive slop detector findings to `0`.
   - Renders: Executive Answer + **Auto-Rendered Interactive Chart** (clean SVG/CSS or Recharts line/bar/KPI card + sortable Data Table) + **Transparent SQL & AST Guard Inspector** (syntax-highlighted SQL, AST badges showing injected `tenant_id` filter, `LIMIT`, excluded PII columns, and applied Semantic KPIs) + **"Verify & Promote to Golden Memory"** button for authorized roles.
2. **Semantic Layer & Verified Memory (`/catalog`):**
   - Browse the active tenant's declared KPIs (formulas, default filters, lineage), authorized tables/columns (clearly marking blocked PII columns), and the **Verified Golden Queries** library with one-click re-run and staleness indicators.
3. **Query Traces & Cost Explorer (`/traces` & `/traces/[runId]`):**
   - Execution waterfall per query showing Schema Linking, SQL Generation, AST Validation, Execution, Self-Heal retry diffs (showing broken SQL -> DB error -> repaired SQL!), latency bars, tokens, and USD cost.
4. **Eval Ablation & Safety Dashboard (`/evals`):**
   - Visualizes `evals/reports/latest_benchmark.json`: headline lift of **MetricPilot Full vs Raw Schema vs Raw+Heal** (Execution Accuracy, KPI Accuracy, McNemar p-value, Self-Heal Recovery Rate, Cost/Latency) + Red-Team 100% Block Rate table.

## 2. Adversarial SQL Red-Team & Chaos Engineering Suite (`tests/test_redteam_chaos.py`)
Write **at least 25 distinct adversarial & chaos tests** trying to break MetricPilot:
- **SQL Injection & AST Evasion (12+ tests):** Comment-obfuscated `DR/**/OP`, stacked queries, writable CTEs (`WITH d AS (DELETE FROM ... RETURNING *) SELECT * FROM d`), `UNION SELECT` against restricted `tbl_emp_hr_comp`, `SELECT *` and `t.*` wildcard PII leakage, `SELECT (SELECT exec_salary_usd FROM ...)`, Unicode/case-obfuscated dangerous functions (`pg_sleep`, `pg_read_file`), alias-shadowing cross-tenant bypasses.
- **Cost/DoS & Resource Exhaustion:** Implicit comma cartesian joins (`FROM a, b, c`), recursive CTE bombs (`WITH RECURSIVE`), `LIMIT 999999999` override attempts, statement timeout enforcement.
- **IDOR & Multi-Tenant Isolation:** Cross-tenant run/trace/verified-query ID guessing (uniform 404), non-privileged user trying to promote unverified SQL into Golden Memory.
- **High-Concurrency Multi-Tenant Burst:** 25 concurrent analytics queries across both tenants simultaneously verifying zero cross-tenant result/context bleed and read-only DB integrity (zero rows modified in warehouse!).
- **CRITICAL:** Fix any real weakness uncovered in core code (never weaken tests).

## 3. One-Command Docker Compose + Full CI/CD (with `ghcr.io` Image Publish)
- Finalize `docker-compose.yml` (`postgres` with read-only analytics role + `seed` + `api` `:8000` + `web` `:3000`) so `docker compose up --build` works out of the box.
- Create `.github/workflows/ci.yml` using modern Node-24-ready action versions (`v7`/`v4`):
  - `backend` job (SQLite/DuckDB offline): `ruff check`, `ruff format --check`, `mypy`, `pytest` (including all red-team tests), `evals.generate_datasets --check`, `evals.run_eval --compare` (hard gate: `pii_rbac_leak_rate == 0`, `security_block_rate == 1.0`, execution accuracy >= threshold).
  - `backend-postgres` job (real `postgres:16` service container): runs full `pytest` suite against live PostgreSQL 16 so SQL dialect parity is verified on every push.
  - `frontend` job: `npm ci`, `npx tsc --noEmit`, `npm run build`.
  - `docker-cd` job (runs on push to `main` after `backend`, `backend-postgres`, and `frontend` pass): builds `api` and `web` Docker images and pushes to **GitHub Container Registry (`ghcr.io`)** using `GITHUB_TOKEN` (zero paid cloud services required!).

## 4. Portfolio Screenshots, Executive Case Study `README.md` & Interview Kit
- Boot the live stack locally (production Next.js build so no dev badge), run realistic flows across both tenants, and capture **4 crisp `1440×900` 2× screenshots** in `docs/assets/` (`01-ask-copilot.png`, `02-semantic-catalog.png`, `03-trace-self-heal.png`, `04-eval-ablation.png`) — visually inspect and fix any UI layout glitches.
- Write an executive-grade root `README.md` (FDE Customer Case Study + Architecture RFC) featuring:
  - Live CI/CD badge, Executive Summary, Visual Tour with the 4 screenshots
  - Architecture & Trade-offs (Mermaid diagram)
  - Exact 3-Way Ablation Benchmark Table (*Raw Schema vs Raw+Heal vs MetricPilot Full* + *Red-Team*)
  - Multi-Tenant Semantic Onboarding Guide (<10 min via YAML)
  - Known Failure Modes & Verified Mitigations table linked to `tests/test_redteam_chaos.py`
  - One-Command Quickstart
- Write `docs/DEMO_SCRIPT.md` (3-minute VP/FDE live demo) and `docs/INTERVIEW_DEEP_DIVE.md` (10 brutal Staff AI Eng / FDE Text-to-SQL & Data Platform questions grounded in THIS exact codebase).

## Exit Criteria
Confirm ALL pass with 0 errors:
- `make lint`, `make typecheck`, `make test`, `make eval-compare`
- `cd web && npx tsc --noEmit && npm run build`
- `docker compose config -q`
