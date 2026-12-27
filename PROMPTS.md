# Hướng dẫn chạy MetricPilot (Repo #2 — Text-to-SQL + Semantic Layer) trong VS Code + Claude Code

Mở thư mục `metricpilot-sql` trong **VS Code**, mở plugin **Claude Code**, chọn model mạnh nhất / Effort Max, rồi chạy lần lượt:

## Bước 1 — Phase 1 (Legacy Warehouses `saas-analytics` + `hospital-ops` + Semantic Layer + `sqlglot` AST Sandbox + Self-Healing + 80-Case Ablation Eval)
Gõ `/run-phase1` hoặc dán:
```text
Read CLAUDE.md and docs/PHASE1_SPEC.md completely. Execute Phase 1 in FULL AUTONOMOUS ENGINEERING MODE from start to finish. Build both messy legacy warehouses (saas-analytics + hospital-ops JCI clinical analytics), declarative YAML Semantic Layer, Hybrid Schema Linker (fastembed ONNX + hashing CI fallback), sqlglot AST security/RBAC/PHI sandbox, self-healing SQL loop + Verified Query HITL memory, 80-case 3-way execution-equivalence ablation eval harness, and full pytest suite. Run make lint, make typecheck, make seed, make test, and make eval-compare until 100% green.
```

Sau khi Phase 1 xong, chốt commit trong Git Bash:
```bash
cd metricpilot-sql
git add -A && git commit -m "feat: complete Phase 1 MetricPilot semantic layer, sqlglot AST sandbox, self-healing SQL, ablation evals"
```

## Bước 2 — Phase 2 (Next.js BI Copilot UI + 25+ SQL Red-Team Tests + Full CI/CD `ghcr.io` + Screenshots + Case Study README)
Gõ `/clear` trong Claude Code, rồi gõ `/run-phase2` hoặc dán:
```text
Read CLAUDE.md, ARCHITECTURE.md, and docs/PHASE2_SPEC.md completely, then inspect the codebase. Execute Phase 2 in FULL AUTONOMOUS ENGINEERING MODE: build the Next.js BI Copilot Dashboard (/web), write and run 25+ adversarial SQL red-team & chaos tests (fixing any real core weaknesses), finalize docker-compose.yml and full CI/CD with ghcr.io image publish, capture 4 clean 1440x900 production screenshots in docs/assets/, and write README.md + docs/DEMO_SCRIPT.md + docs/INTERVIEW_DEEP_DIVE.md. Verify everything passes 100%.
```
