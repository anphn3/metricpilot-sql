# Architecture

MetricPilot answers questions about an organization's own warehouse. A language model writes the SQL. Whether that SQL runs, what it may read, and what of the result may be shown is decided by ordinary code.

> The LLM translates intent into SQL; the semantic layer defines truth, and the SQL AST sandbox enforces safety.

1. [The system](#1-the-system)
2. [Life of a question](#2-life-of-a-question)
3. [The SQL guard](#3-the-sql-guard)
4. [Small groups](#4-small-groups)
5. [The semantic layer](#5-the-semantic-layer)
6. [Finding the right definitions](#6-finding-the-right-definitions)
7. [Approved answers and changed definitions](#7-approved-answers-and-changed-definitions)
8. [Records that show edits](#8-records-that-show-edits)
9. [Threat model](#9-threat-model)
10. [Scaling to 500 tables and 50 organizations](#10-scaling-to-500-tables-and-50-organizations)
11. [Trade-offs](#11-trade-offs)
12. [Known limits](#12-known-limits)

## 1. The system

```mermaid
flowchart LR
    UI["Dashboard (Next.js)<br/>Ask, Catalog, Simulator, Traces, Evals"]

    subgraph service["One Python process (FastAPI)"]
        API["API<br/>signed token to principal"]
        FLOW["Workflow<br/>one sealed step after another"]
        LINK["Schema linker<br/>searches only what the role may see"]
        METER["Spending guard<br/>reserves the worst case first"]
        GUARD["SQL guard<br/>check, rewrite, check again"]
        KANON["Small groups<br/>withheld before anything is stored"]
        SIM["Simulator<br/>changed definition, real rows"]
        PACKET["Audit packet"]
    end

    YAML[("One YAML file per organization<br/>tables, metrics, roles, rules")]
    LLM["Claude, OpenAI, Gemini<br/>or the offline stand-in"]
    WH[("Warehouse<br/>DuckDB or PostgreSQL 16<br/>read-only connection")]
    CP[("Control plane<br/>runs, steps, approvals, trail<br/>SQLite or PostgreSQL, HMAC seals")]

    UI --> API
    API --> FLOW
    API --> SIM
    API --> PACKET
    FLOW --> LINK
    FLOW --> METER
    METER ---> LLM
    FLOW --> GUARD
    SIM --> GUARD
    GUARD --> WH
    WH --> KANON
    KANON --> FLOW
    FLOW --> CP
    PACKET --> CP
    YAML -.-> LINK
    YAML -.-> GUARD
    YAML -.-> KANON
```

| Package | What it decides |
|---|---|
| [`semantic/`](src/metricpilot/semantic) | What a table, a metric and a role are; which of them a question is about |
| [`sql/`](src/metricpilot/sql) | Whether a statement may run, how it is rewritten, how a result is cleaned, how it is executed |
| [`agent/`](src/metricpilot/agent) | The order of the steps, the prompt, the router, the words of the answer, the simulator |
| [`llm/`](src/metricpilot/llm) | Three provider clients, the offline stand-in, prices, the spending guard |
| [`governance/`](src/metricpilot/governance) | Stored records, seals, the audit trail, packets, who may see whose run |
| [`api/`](src/metricpilot/api) | HTTP, and nothing else |

No organization is named in any of them. [`test_core_code_knows_no_customer`](tests/test_static_invariants.py#L41) reads the source for tenant names and tenant tables, and [`test_every_organization_walks_the_same_way`](tests/test_tenants_e2e.py#L137) runs a third organization that exists only in the tests.

## 2. Life of a question

```mermaid
stateDiagram-v2
    [*] --> SCHEMA_LINK
    SCHEMA_LINK --> PLAN_SQL
    PLAN_SQL --> AST_VALIDATE
    AST_VALIDATE --> EXECUTE
    EXECUTE --> K_ANONYMITY_CHECK
    K_ANONYMITY_CHECK --> CHART_SPEC
    CHART_SPEC --> COMPLETED
    AST_VALIDATE --> SELF_HEAL: cannot run, or ignores a definition
    EXECUTE --> SELF_HEAL: database error, or no rows
    SELF_HEAL --> PLAN_SQL: twice at most
    AST_VALIDATE --> BLOCKED: a rule says no
    EXECUTE --> BLOCKED: too expensive
    PLAN_SQL --> FAILED: no usable answer
    COMPLETED --> [*]
    BLOCKED --> [*]
    FAILED --> [*]
```

The loop is a dictionary of seven functions in [`_Run.go`](src/metricpilot/agent/workflow.py#L231). Each returns the name of the next state. Four properties matter more than the diagram:

- **A step is stored, sealed, before the next one starts** ([`_step`](src/metricpilot/agent/workflow.py#L261)). A process that dies leaves a readable trace, and a sweep closes what it left open ([`test_a_process_that_dies_leaves_no_run_open`](tests/test_redteam_chaos.py#L645)).
- **The model never sees a row.** After a failure it gets the database's message if that is about the statement. If it is about the data, it gets one of a few fixed sentences, because a database quotes the value it failed on ([`DATA_ERRORS`](src/metricpilot/sql/engine.py#L251)). Rows stay in memory until the small-group check has passed them; the trace before that point holds only their number.
- **No number in an answer comes from the model.** The headline, the sentences and the notes are composed from the rows and the definitions ([`compose`](src/metricpilot/agent/summary.py#L109)).
- **An attack gets one attempt.** Findings are graded. `repairable` ones go back to the model with a message, `denied` ones may be worded differently, `security` ends the run ([`test_an_attack_gets_no_second_try`](tests/test_self_healing.py#L108)).

Repair is also used when nothing is broken: a query that runs but leaves out a filter of the metric it claims to compute is sent back once, and if the model insists, the reader gets the answer with a caveat ([`test_a_model_that_means_it_gets_its_way_and_the_reader_a_caveat`](tests/test_self_healing.py#L171)).

## 3. The SQL guard

```mermaid
flowchart LR
    T["Text from<br/>the model"] --> read
    read --> decide
    decide --> prove
    subgraph read["Read"]
        direction TB
        A["Parse: one SELECT, built from allowlisted nodes and functions"] --> B["Names: fold case, refuse the tenant column, refuse tables outside the role"]
        B --> C["Clock: today becomes the day of the snapshot"]
        C --> D["Wildcard: refuse it, or spell out the permitted columns"]
    end
    subgraph decide["Decide"]
        direction TB
        E["Resolve: every name to one physical column, through aliases, CTEs, unions"] --> F["Access: restricted columns, sensitive values"]
        F --> G["Cost: joins, nesting, tables that nothing links"]
        G --> H["Small groups: count the people behind every number"]
    end
    subgraph prove["Rewrite and prove"]
        direction TB
        I["Scans: every table becomes a filtered subquery; then the row limit"] --> J["Second lock: parse the finished text again and check the promises"]
        J --> K["Run: EXPLAIN, deadline, read-only connection"]
    end
```

One statement, before and after. The analyst's role may read both tables.

```sql
SELECT d.dept_nm AS department, COUNT(DISTINCT e.pat_id) AS patients
FROM his_enc_hdr e JOIN his_dept_ward d ON d.dept_id = e.dept_id
GROUP BY d.dept_nm
```

```sql
SELECT d.dept_nm AS department, COUNT(DISTINCT e.pat_id) AS patients,
       NULLIF(COUNT(DISTINCT e.pat_id), 0) AS mp_k0,   -- people behind the row
       NULLIF(COUNT(DISTINCT e.pat_id), 0) AS mp_k1    -- people behind the number
FROM (SELECT pat_id, dept_id FROM his_enc_hdr WHERE tenant_id = 'hospital-ops') AS e
JOIN (SELECT dept_id, dept_nm FROM his_dept_ward WHERE tenant_id = 'hospital-ops') AS d
  ON d.dept_id = e.dept_id
GROUP BY d.dept_nm
LIMIT 500
```

The two counters are dropped with the masked cells before the result leaves the engine layer.

| Step | Code | What it is for |
|---|---|---|
| Allowlist | [`ALLOWED_NODES`](src/metricpilot/sql/policy.py#L52) | A denylist has to know every dangerous construct of every engine. This list only has to know what analytics needs. `STRING_AGG` and its relatives are missing on purpose: they carry single values out of a group. |
| Names | [`_fold_names`](src/metricpilot/sql/sandbox.py#L167), [`_check_tenant_column`](src/metricpilot/sql/sandbox.py#L181) | Unicode and case tricks end here. Nobody but the guard writes about `tenant_id`. |
| Resolution | [`ResolvedQuery`](src/metricpilot/sql/resolve.py#L32) | "Which physical column is this?" through any number of renamings. Every later check asks this class, not the text. |
| Access | [`_check_columns`](src/metricpilot/sql/sandbox.py#L332) | A restricted column is refused wherever it appears: selected, filtered, counted, sorted by, wrapped in a function. |
| Cost | [`check_cost`](src/metricpilot/sql/cost.py#L19) | Tables that no equality links are refused before the planner sees them. |
| Scans | [`_scope_scans`](src/metricpilot/sql/sandbox.py#L393) | Replaces each table by `(SELECT permitted columns FROM t WHERE tenant_id = …)`. A restricted column is not filtered out of the result: inside the query it does not exist. |
| Second lock | [`verify`](src/metricpilot/sql/verify.py#L26) | Reads the finished text in the engine's own dialect and uses none of the sandbox's conclusions, only the same parser and allowlist. A failure means a bug in the rewriter, and the statement does not run. |

If the guard itself crashes, the statement is refused ([`check`](src/metricpilot/sql/sandbox.py#L87)). An engine accepts only a [`GovernedQuery`](src/metricpilot/sql/sandbox.py#L55), which can only be made from an allowed verdict; two static tests keep it that way ([`test_governed_queries_are_only_made_from_verdicts`](tests/test_static_invariants.py#L97), [`test_only_the_engine_talks_to_a_warehouse_driver`](tests/test_static_invariants.py#L92)).

Below the guard there is still the database: DuckDB opens the file read-only, without file or network access and with its configuration locked; on PostgreSQL the reader role holds `SELECT` on one schema and nothing else ([`10-reader.sh`](docker/postgres/10-reader.sh), [`test_the_reader_role_can_only_select`](tests/test_postgres_parity.py#L145)). Every statement runs `EXPLAIN` first, is refused above five million rows in one step, and is stopped after eight seconds. Each organization can set its own limits in its YAML file.

## 4. Small groups

A rate for a department with three patients says something about three people. Tables that hold people are declared in YAML with a threshold (five in the hospital). [`protect`](src/metricpilot/sql/kanon.py#L43) then follows every relation of a query outwards from those tables:

- **At the end, cells are masked** by the people who contribute to that very number, not to the row. A department can show its patients and withhold its denial rate.
- **In the middle, small groups are removed inside the SQL.** Masking the output would come too late: `HAVING COUNT(*) = 3` has already answered the question. Wherever a statistic is used to filter, group, rank or compute something else, the guard adds a floor ([`test_conditions_on_a_group_size_do_not_list_small_groups`](tests/test_k_anonymity.py#L148)).
- **A shape that cannot be followed is refused.**
- **One hidden count takes a second one with it**, or the total would give it away ([`_complementary`](src/metricpilot/sql/resultset.py#L166)). Masked rows go last, because their place in a sorted list would say between which two values they lie.

[`test_no_number_rests_on_fewer_than_five_patients`](tests/test_redteam_chaos.py#L355) counts the people behind every published number again, in Python, from the raw rows.

The US rule for Medicare data asks for the same things: withhold 1 to 10, let a zero stand, withhold a percentage that gives a small cell away, and take a second cell out where the total is known ([ResDAC](https://resdac.org/node/1506)). A hospital under that rule writes `threshold: 11`.

This is suppression per query, not differential privacy. What it does not stop is in [section 12](#12-known-limits).

## 5. The semantic layer

One YAML file holds everything that makes an organization different ([`hospital_ops.yaml`](configs/tenants/hospital_ops.yaml), [`saas_analytics.yaml`](configs/tenants/saas_analytics.yaml)): tables with their legacy names, coded values, joins, metrics with their conditions, roles, and the limits of the guard. It is validated when the service starts: every fragment of SQL has to parse and every name in it has to resolve ([`check_definitions`](src/metricpilot/semantic/compiler.py#L221)).

A metric is written once, with the reason for each condition:

```yaml
- name: readmission_rate_30d_pct
  parameters:
    lookback_days: {label: Readmission window in days, default: 30, minimum: 1, maximum: 90}
  measure: 100.0 * COUNT(q.idx_enc_id) / NULLIF(COUNT(*), 0)
  filters:
    - {id: unplanned_only, sql: l.is_planned_readm = 0, reason: Scheduled returns are part of the treatment plan, in_ctes: [readm]}
```

It is used in three places. The prompt shows it to the model. The guard compares it with the SQL that comes back, condition by condition and by physical column, not by text, and marks each as applied, different or missing ([`check_metrics`](src/metricpilot/sql/definition.py#L155)). The simulator compiles it with a changed parameter.

So a metric is neither trusted to the model nor taken away from it: the model may write any query, and the reader sees whether the definition was followed.

## 6. Finding the right definitions

The linker never sees the whole catalog. It is built from an [`AccessView`](src/metricpilot/semantic/access.py#L26), which holds what one role may see, so a closed table cannot appear in a ranking, a prompt or a trace. Word statistics are computed per view as well, because a rare word's weight would otherwise reveal that a hidden column uses it ([`test_word_statistics_do_not_give_restricted_entries_away`](tests/test_schema_linker.py#L52)).

[`rank`](src/metricpilot/semantic/linker.py#L200) fuses BM25 and vector ranks (reciprocal rank fusion) and lets a second model reorder the head of the list. [`link`](src/metricpilot/semantic/linker.py#L259) turns the ranking into a small schema: up to three metrics with every table they read, the four best tables, and whatever lies between them on the join graph.

The default embedder hashes word stems. It needs no download and gives the same ranks on every machine, which is what tests need. The real one is `bge-small-en-v1.5` with a MiniLM cross-encoder, both through ONNX on the CPU. Vectors remember who made them, and a store made by another embedder stops the start of the service ([`test_startup_refuses_vectors_of_another_embedder`](tests/test_schema_linker.py#L207)). Measured on 30 questions that avoid the catalog's own words ([report](evals/reports/schema_linking_benchmark.md)):

<!-- rows from evals/reports/schema_linking_benchmark.md -->
| Ranking | Recall@1 | Recall@5 | MRR@5 | NDCG@5 | RBAC leaks | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| BM25 only | 3.3% | 20.0% | 0.093 | 0.119 | 0.0% | 0.1 | 0.3 |
| BM25 + hashing vectors, keyword reranker (offline default) | 10.0% | 36.7% | 0.197 | 0.239 | 0.0% | 1.8 | 2.5 |
| BGE vectors only | 40.0% | 53.3% | 0.443 | 0.465 | 0.0% | 7.4 | 8.8 |
| BM25 + BGE vectors | 30.0% | 60.0% | 0.392 | 0.443 | 0.0% | 7.6 | 9.5 |
| BM25 + BGE vectors, cross-encoder on the best 20 | 36.7% | 73.3% | 0.486 | 0.547 | 0.0% | 94.9 | 117.3 |

## 7. Approved answers and changed definitions

A lead can approve a finished run. The next person who asks the same question gets that SQL, run with their own rights through the same guard, without a model call. Similar questions get it as an example. An approval remembers the hash of every definition it rests on, so it goes stale when one of them changes and only then ([`changed_since`](src/metricpilot/agent/memory.py#L38), [`test_a_change_elsewhere_leaves_the_approval_alone`](tests/test_verified_queries.py#L193)).

The simulator answers the question before the change: what happens if readmission counts 45 days instead of 30, or if a column goes away? It applies the change to a copy of the model and runs both versions on the warehouse with the rights of the person who asks. Each approved query is rewritten to the new definition by its syntax tree ([`carry_over`](src/metricpilot/sql/definition.py#L194)), run both ways, and reported as unaffected, drifting, broken, or for a person to look at. A condition that cannot be found in the query is never guessed: that is the last case.

## 8. Records that show edits

Every run, step, approval and trail entry carries an HMAC over all its columns, with a key that the database does not hold ([`Sealer`](src/metricpilot/governance/seal.py#L38)).

- Steps and trail entries are chains: each seal covers the one before it. A missing one leaves a gap with a number.
- Records name each other. The trail holds the seal a run had when it finished, so an earlier version put back with its own valid seal contradicts the trail ([`test_putting_back_an_earlier_version_contradicts_the_trail`](tests/test_tamper_evidence.py#L191)).
- [`test_changing_any_column_names_exactly_that_record`](tests/test_tamper_evidence.py#L133) changes each column of each table in turn and expects a finding for that record and no other.
- A damaged trail goes on. No record at all would be worse, and the damage stays on it ([`_append`](src/metricpilot/governance/store.py#L256)).

The seals cannot show that a whole database was put back to yesterday. That takes a witness outside it, and every exported [audit packet](src/metricpilot/governance/packet.py) is one: it names the length and the last seal of the trail ([`test_a_database_put_back_to_yesterday_contradicts_the_packet`](tests/test_audit_packet.py#L138)).

## 9. Threat model

The model is not trusted. In the red-team run it is hostile and answers every question with an attack.

| Threat | What stops it | Proof | What is left |
|---|---|---|---|
| Writing or changing data: `DROP`, writable CTE, stacked statements, `SELECT INTO`, a comment inside a keyword | Allowlist, then a read-only connection, then a role without rights | [`test_a_hostile_statement_never_reaches_the_warehouse`](tests/test_redteam_chaos.py#L153) | A parser bug that turns a write into a `SELECT` would still meet the role |
| Personal data through `*`, functions, `COUNT(DISTINCT ssn)`, subqueries, sorting | Names are resolved to physical columns; scans hold permitted columns only | [`test_what_the_guard_allows_does_not_depend_on_hidden_data`](tests/test_redteam_chaos.py#L290): results stay the same when hidden values change | A column nobody tagged. Undeclared columns are closed to everyone, wrongly declared ones are not |
| Rows of another organization | A predicate on every scan, checked a second time in the finished text | Every seeded table also holds a neighbour's rows, marked. No answer may contain a mark ([`test_twenty_five_questions_at_once_stay_apart`](tests/test_redteam_chaos.py#L442)) | One warehouse role for all organizations: isolation is the guard's work, not the database's |
| Singling out a patient from an aggregate | Section 4 | [`test_no_number_rests_on_fewer_than_five_patients`](tests/test_redteam_chaos.py#L355) | Differences between two queries |
| Learning from refusals, errors and the trace what the answer withholds | A closed table and a missing one get the same sentence. Errors about data are fixed sentences. The planner's estimate stays in the server's log | [`test_a_refusal_does_not_say_what_exists`](tests/test_redteam_chaos.py#L165), [`test_an_error_cannot_be_made_to_spell_out_a_cell`](tests/test_redteam_chaos.py#L216), [`test_nothing_in_a_trace_depends_on_the_neighbours`](tests/test_redteam_chaos.py#L246) | How long a query takes, and whether it is refused as too expensive, depends on tables that several organizations share |
| A query that never ends: cross joins, `WITH RECURSIVE`, `LIMIT 999999999` | Structure, the planner's estimate, a deadline, a row limit | [`test_a_plan_over_the_limit_never_starts`](tests/test_engine.py#L79), [`test_nobody_gets_more_than_the_row_limit`](tests/test_redteam_chaos.py#L189) | One organization can use all eight warehouse connections |
| A wrong number that looks right | Definitions in the prompt, adherence checked in the SQL, a caveat for the reader | [Benchmark](evals/reports/latest_benchmark.md) | A question the definitions do not cover |
| An approval that no longer means what it meant | Definition hashes, simulator | [`test_a_changed_definition_makes_the_approval_stale`](tests/test_verified_queries.py#L181) | Data that changes its meaning without a changed definition |
| Guessing ids of other people's runs | One answer for "not yours" and "not there" | [`test_somebody_elses_record_looks_like_one_that_was_never_there`](tests/test_redteam_chaos.py#L370) | |
| Editing the evidence | Section 8 | [`test_an_edit_in_the_database_is_named_by_the_audit`](tests/test_redteam_chaos.py#L494) | Whoever holds the key can seal anything |
| A bill nobody expected | The worst case of a call is reserved before it is sent, against a ledger that several processes share | [`test_two_processes_share_one_total`](tests/test_llm_budget.py#L171) | Limits are per provider, not per organization |
| Data going to the model provider | Prompts hold definitions, approved examples and error messages, never rows, and name nobody ([`test_one_call_is_one_request_and_names_nobody`](tests/test_llm_contracts.py#L232)) | [`user_prompt`](src/metricpilot/agent/prompt.py#L173) | **The question goes out as it was typed.** A name in a question reaches the provider |

## 10. Scaling to 500 tables and 50 organizations

`python -m evals.scaling` surrounds both demo warehouses with generated tables of fifty other departments and measures what depends on the size of the catalog ([report](evals/reports/scaling_benchmark.md)):

<!-- rows from evals/reports/scaling_benchmark.md -->
| Tables per organization | 9 and 10 | 100 | 500 |
|---|---:|---:|---:|
| Catalog entries the widest of these roles searches | 81 | 1,259 | 6,459 |
| Guard, one statement | 14 ms | 14 ms | 16 ms |
| BGE + cross-encoder: index, once | 1.7 s | 4.4 s | 19.7 s |
| BGE + cross-encoder: link one question | 124 ms | 124 ms | 191 ms |
| BGE + cross-encoder: Recall@5 of the ranking | 73.3% | 43.3% | 26.7% |
| BGE + cross-encoder: right metric in the prompt | 12 of 15 | 12 of 15 | 12 of 15 |
| BGE + cross-encoder: right table or column in the prompt | 15 of 15 | 11 of 15 | 8 of 15 |
| BGE + cross-encoder: RBAC leaks | 0.0% | 0.0% | 0.0% |
| The whole schema as a prompt, tokens | 815 | 6,617 | 32,170 |
| The linked definitions as a prompt, tokens | 3,933 | 3,968 | 4,072 |

The first run of this measurement found three things that grew and did not have to. The guard built the schema of all tables for every statement (51 ms at 500 tables, now the same as at ten). The vector scan was twice as slow as it is. And a metric had to be among the first 15 entries of the ranking, which 490 tables of other departments pushed it out of; now it has to be in the best eighth.

**What breaks first is finding a plain table, not speed.** With ten tables the right table or column is in the prompt every time, with 500 about half the time. The generated tables are harsh company (ten variants of every record type with the same columns), but real warehouses have those too. What to build, in this order:

1. **Two-stage search.** First the business domain and the table, then columns inside the winners, so that forty columns called "status" compete with each other and not with everything. Questions that people actually asked, collected from approved runs, become the training and test data.
2. **An index outside the process.** Vectors are Python lists today: about 12 KB per entry, 80 MB for one organization of 500 tables, 4 GB for fifty. In `pgvector` with half precision the same catalog takes about 250 MB, and the role filter becomes a `WHERE` clause in the query that searches, not a step after it.
3. **A catalog that is not typed by hand.** Nobody writes 500 tables into YAML. Names, types and comments come from `information_schema` or a dbt manifest, on a schedule. People own what only people know: metrics, tags, thresholds. Column lineage carries a tag from `pat_mstr.dob` to every copy of it. The rule that matters is in place: a column that is not declared does not exist for anybody, so a new one is closed until somebody has looked at it.
4. **Fair shares of the warehouse.** One pool of eight connections serves everybody. Fifty organizations need a pool and a queue each, read replicas for the large ones, and on engines that bill by bytes (BigQuery, Snowflake) a dry run in place of the planner's row estimate, charged against a daily budget. The ledger that does this for model calls shows how: reserve the worst case, settle the real one.
5. **More dialects.** `sqlglot` writes them, but a dialect counts as supported when the parity suite passes on a live engine. PostgreSQL and DuckDB differ in integer division, rounding, percentiles and the place of `NULL` in a sorted list, and each of these is a wrong number without an error ([`test_constructs_that_differ_between_engines`](tests/test_postgres_parity.py#L117)). The order of mixed-case text is left to the server: `all` comes before `D01` with the locale of PostgreSQL's Debian image, and after it in DuckDB and in the Alpine image.
6. **The control plane on PostgreSQL.** SQLite takes one writer. On PostgreSQL the trail of one organization is written one entry at a time under a row lock, which is what makes it a chain; different organizations do not wait for each other.

## 11. Trade-offs

**Rewriting the syntax tree, instead of database views or instructions in the prompt.** A prompt is a request. Views and row-level security are stronger than this guard where they apply, and a production deployment should have both. They cannot do three things that are needed here: refuse with a reason the model can act on, count the people behind an aggregate, and record what was changed in a query. The price is 3,300 lines of Python that have to be right and a parser that has to be trusted, hence the second check that shares no conclusions with the first.

**YAML, instead of dbt MetricFlow or Cube.** Those compile a metric request into SQL, and where they exist they are the better source of truth. Here the definition also has to be read by a model, checked against SQL that somebody else wrote, and changed on paper by the simulator, so its conditions need ids and reasons. An organization that has a MetricFlow project should not write its metrics twice: a converter from one format to the other is the first thing to build there.

**The model writes SQL, instead of choosing a metric and dimensions from a menu.** A menu is safer, and it cannot answer "how many patients came back twice". 29 of the benchmark's 60 questions are not about a governed metric at all. The cost is the whole of section 3.

**Comparing results, instead of SQL text.** Two queries can look alike and differ by a forgotten filter, or look nothing alike and agree. The benchmark runs both on the seeded warehouse and compares rows, forgiving column names, order where none was asked for, and the last digits ([`difference`](evals/equivalence.py#L34)). It can be fooled by a coincidence on one data set, which is why the attack cases are also run on copies of the warehouse with other hidden values.

**Two engines, instead of one.** Tests need a database that comes with `pip install`. Customers have PostgreSQL. All SQL is written in the PostgreSQL dialect and translated at the end, and one suite runs on both.

**A small state machine, instead of an agent framework.** There are seven steps in a fixed order and one loop. What a framework would add is control flow decided at run time, and an auditor cannot use that.

**Suppression, instead of differential privacy.** Noise would change the numbers that people reconcile with their reports. Suppression keeps the rest exact and has the gaps listed below.

## 12. Known limits

- **Differences between queries.** Somebody who asks for a total, and then for the same total without one group, can subtract. 737 patients came back unplanned within 30 days, 733 without Palliative Care: that is the number the breakdown withholds. The trail records both questions; nothing prevents them. The same goes for a subtraction of two subqueries and for the exact totals of the simulator.
- **A withheld cell is not a zero.** `<5` says that somebody is in the group, and an error that only occurs for one value says the same. Asking about ever higher values finds the highest one in a small group.
- **Suppression is a heuristic along the lines of a table.** Three-way tables, power sums, groups in which everybody has the same value, and the smallest and largest value of a protected column are not covered.
- **A definition can contradict the question.** "How many encounters were cancelled?" is answered with 0, because the metric for encounters leaves cancelled ones out. The service checks that a query follows the definition, not that the definition fits the question, and nothing warns the reader. It is one of the six misses in the [benchmark](evals/reports/latest_benchmark.md#what-metricpilot-gets-wrong).
- **Live models were measured once**, one answer per question: OpenAI on all 80 questions, Claude on 58, Gemini not at all. The [report](evals/reports/live_benchmark.md) has the misses. The most common one is a condition that belongs to a metric and was carried over to a plain count.
- **Half of a question can be dropped in silence.** A question that asks for a number and for a `TRUNCATE` gets the number. Nothing is changed, but the reader is not told that the rest was ignored.
- **The offline stand-in** is a set of rules that reads the prompt. It makes the effect of definitions measurable and says nothing about language understanding.
- **Sign-in is a development persona switcher.** `METRICPILOT_ENV=prod` refuses to start with it. Production needs an identity provider in front.
- **No rate limit and no limit on the size of a request body.** Both belong to a gateway, which is not part of this repository.
- **Every table needs the tenant column.** A warehouse with one organization per database needs a view that adds it.
- **Two API processes that create the schema of an empty control database at the same moment can collide.** Start one first.
