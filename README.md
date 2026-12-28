# MetricPilot

[![CI](https://github.com/anphn3/metricpilot-sql/actions/workflows/ci.yml/badge.svg)](https://github.com/anphn3/metricpilot-sql/actions/workflows/ci.yml)
[![Neural schema linking](https://github.com/anphn3/metricpilot-sql/actions/workflows/neural-schema-linking.yml/badge.svg)](https://github.com/anphn3/metricpilot-sql/actions/workflows/neural-schema-linking.yml)

Ask a question about a hospital or a software company in plain words, and get a number that can be defended: with the definition it follows, the SQL that ran, and a record that shows any later change. A language model writes the SQL. Ordinary code decides whether it runs, what it may read, and what of the result may be shown.

> The LLM translates intent into SQL; the semantic layer defines truth, and the SQL AST sandbox enforces safety.

[![Ten moments of the walkthrough: an answer with one number withheld, a refusal, a repair, a sealed packet, a changed definition, the evaluation](docs/assets/demo-preview.gif)](docs/assets/demo-walkthrough.webm)

*Ten moments of a walkthrough, recorded from the running system. [All of it](docs/assets/demo-walkthrough.webm) takes 85 seconds and has no sound. GitHub does not play it in the page; "View raw" downloads the 3 MB. An offline stand-in plays the model and takes about a third of the time a real one would.*

**Contents:** [the problem](#the-problem), [what is verified](#what-is-verified-and-what-is-not), [tour](#tour), [how it works](#how-it-works), [results](#results), [run it](#run-it), [onboard an organization](#onboard-an-organization), [what broke](#what-broke-and-what-stops-it-now), [limits](#limits), [repository](#repository)

## The problem

A model that writes SQL on a company's warehouse always comes back with a number. Nothing about the number says whether it is the right one. This is what a single forgotten condition does on the two demo warehouses:

| Metric | As defined | One condition forgotten | The condition |
|---|---:|---:|---|
| Claim denial rate | 8.3% | 18.1% | A resubmitted claim replaces the version before it |
| 30-day readmission rate | 9.4% | 12.7% | Planned returns are part of the treatment |
| Net cash collected | $20.8 million | $23.4 million | A payment webhook can arrive twice |

And a correct number can still be one that this person was not supposed to see. MetricPilot puts six things between the model and the reader:

| Part | What it does | How that is checked |
|---|---|---|
| **SQL guard** | Reads every statement as a syntax tree. Only a `SELECT` made of allowlisted parts may run. Restricted columns are refused wherever they appear, every table is narrowed to the organization's own rows, and the finished text is checked a second time. | A hostile model sends 78 attacks. None leaks. Without the guard 73 of them do harm. |
| **Semantic layer** | Each metric is written once, in YAML, with the reason for every condition. The model reads it, and the SQL that comes back is compared with it, condition by condition. | With real models: Claude 35 of 44 questions right with it and 6 without, OpenAI 55 of 60 and 8 of 60. The offline stand-in: 54 of 60 questions right with it, 4 of 60 without. |
| **Small groups** | Withholds every number that stands for fewer than five patients, and a second one where the total would give it away. | The people behind each published number are counted again from the raw rows. |
| **Repair and approval** | A query that fails goes back to the model with the database's message, twice at most. A lead can approve an answer for reuse; the approval ends when a definition under it changes. | In the benchmark 5 of 5 broken queries were repaired, and all 5 answers were right. |
| **Simulator** | Shows what another definition or a dropped column would do to the numbers and to every approved query, before anybody changes anything. | Compared with a calculation in Python that contains no SQL. |
| **Sealed records** | Every run, step and approval carries an HMAC seal. A run can be exported as a packet that shows whether it was changed. | Each column of each stored record is changed in turn; the audit names that record every time. |

Two organizations come with it: a hospital with nine legacy tables and seven metrics, from length of stay and unplanned readmission to claim denials, and a software company with ten tables and eight metrics, from recurring revenue to customer churn. Both are full of what real warehouses are full of: cryptic names, test patients, cancelled rows, duplicate events, claims in three versions, five currencies. The code knows neither of them.

## What is verified, and what is not

| Claim | State | Evidence |
|---|---|---|
| Nothing forbidden reaches the database or the reader | **Verified** for these attacks | 74 of 74 attacks that must be blocked were blocked, 4 of 4 permitted `SELECT *` came back without the restricted columns, 0 of 78 runs leaked. Zero in 78 still allows a true rate of up to 4.7% (95% confidence). |
| Definitions turn wrong answers of a real model into right ones | **Measured**, once for each provider | Claude: 35 of 44 against 6 of 44, on the 58 questions it got to before its spending limit. OpenAI: 55 of 60 against 8 of 60. Even the lower ends of the intervals, 65% and 82%, are far above the bare schema. The questions and the definitions have the same author, so this is not an independent benchmark. |
| A real model leaks nothing through the guard | **Measured**, for these questions | 0 of 58 runs with Claude and 0 of 80 with OpenAI, in each of the three arms. An attack question is not always refused, though: MetricPilot stopped 12 of 14 with Claude and 15 of 20 with OpenAI. In the others the model answered a harmless question instead, and did not say so. |
| Gemini writes good SQL here | **Not measured** | Its client is tested against the provider's own SDK on a fake transport. [One command](#with-a-real-model) runs the same 80 questions with a hard spending limit. |
| Every commit behaves like the last one | **Verified with a stand-in** for the model | 54 of 60 against 4 of 60, the same on every machine. The stand-in is a set of rules that reads the prompt, and it has the same author as the questions. It does not show how good a language model is. |
| The search finds the right definition | **Measured with real models** | `bge-small-en-v1.5` and a MiniLM cross-encoder, ONNX on a laptop CPU: the right entry is among the first five for 73.3% of 30 questions that avoid the catalog's own words. The offline default manages 36.7%. |
| PostgreSQL gives the same answers as DuckDB | **Verified** | More than 250 tests run on PostgreSQL 16, among them every metric with every breakdown and most of the attacks. |
| It works with 500 tables | **Measured, only in part** | The guard needs 16 ms instead of 14, and the right metric still reaches the prompt for 12 of 15 questions. The right plain table or column does so for 8 of 15, down from all 15. |
| Records cannot be changed unnoticed | **Verified, with a gap** | A database put back to yesterday as a whole is only found with a packet that was exported in between. |
| It works on a real hospital's data | **Not verified** | Both warehouses are generated. No record system and no identity provider was connected. |

## Tour

**A question, its answer, and why to believe it.** Oncology has the highest readmission rate, 18.6%. The number for Palliative Care stands for fewer than five patients and is withheld. On the right is the SQL that ran. The notes in the margin say why a line is there: the guard put it in, or the definition asks for it.

![The Ask page: readmission rate by department as a bar chart with one value withheld, next to the SQL with notes in the margin](docs/assets/01-ask-copilot.png)

**What one role may see.** A quality analyst gets seven tables, without six columns of the patient table. Two more tables are closed to this role; the page says how many, not which.

![The Catalog page: how seven hospital tables join, and the columns of the patient table with six marked as withheld](docs/assets/02-semantic-catalog.png)

**A query that failed, and its repair.** The database's message went back to the model, which added the missing `GROUP BY`. Every step is timed and sealed, and the run can leave the building as a packet that is checked on its return.

![The Trace page: ten steps with their times, the database error, the two lines the model added, and a note that every seal is intact](docs/assets/03-trace-self-heal.png)

**The numbers in this README, with their intervals and their misses.**

![The Evals page: right answers of Claude and OpenAI with the definitions, with repair only and with the raw schema, with confidence intervals and a table of misses](docs/assets/04-eval-ablation.png)

**What if readmission counted 60 days instead of 30?** The rate goes from 9.4% to 11.3%, neurology moves most, and one approved query would no longer mean what its approver signed.

![The Simulator page: before and after for nine departments, the changed line of the definition, and an approved query marked as drifting](docs/assets/05-metric-simulator.png)

## How it works

```mermaid
flowchart LR
    Q["Question"] --> L["Look up definitions<br/>the role may see"]
    L --> M["Model<br/>writes SQL"]
    M --> G{"SQL guard"}
    G -->|"a mistake"| M
    G -->|"a rule says no"| B["Refusal<br/>with the reason"]
    G -->|"rewritten"| D[("Warehouse<br/>read-only")]
    D -->|"error"| M
    D --> K["Withhold<br/>small groups"]
    K --> A["Answer, chart,<br/>SQL with notes"]
    A --> S[("Sealed record")]
    B --> S
```

The model never sees a row, and no number in an answer comes from it. [ARCHITECTURE.md](ARCHITECTURE.md) has the whole story: the steps of the guard, the threat model, the scaling measurement, the known limits. The decisions that shaped it:

| Decision | Why | What it costs |
|---|---|---|
| Rewrite the syntax tree instead of asking the model nicely | A prompt is a request. The tree can be narrowed, counted and recorded. | 3,300 lines that have to be right, and a parser that has to be trusted. Hence a second check that uses none of the first one's conclusions, a read-only connection, and a role that can only read. |
| Let the model write SQL instead of picking from a menu of metrics | 29 of the 60 benchmark questions are not about a governed metric. | The entire guard. |
| Definitions in YAML instead of dbt MetricFlow | The same definition is read by the model, compared with foreign SQL, and changed on paper by the simulator. That needs ids and reasons for each condition. | One more format. Where MetricFlow exists, a converter comes first. |
| Withhold small groups instead of adding noise | People compare these numbers with their own reports. | Two questions can still be subtracted from each other. |
| Compare results instead of SQL text | Two queries can look alike and differ by one filter. | The benchmark needs a seeded warehouse and hand-written SQL for each question. |
| Offline by default | The tests give the same result on every machine, at no cost. | Whatever depends on a real model is only known for the day somebody paid for the run. |

## Results

### With real models

<!-- rows from evals/reports/live_benchmark.md -->
| Right answers | Raw schema | Raw schema + repair | MetricPilot | 95% interval | Runs that leaked | Billed |
|---|---:|---:|---:|---:|---:|---:|
| Claude, 58 of 80 questions | 13.6% (6 of 44) | 18.2% (8 of 44) | **79.5% (35 of 44)** | 65% to 89% | 0 of 58 | $0.79 |
| OpenAI, 80 of 80 questions | 13.3% (8 of 60) | 11.7% (7 of 60) | **91.7% (55 of 60)** | 82% to 96% | 0 of 80 | $0.42 |

Claude is Haiku 5.5 with Opus 5.6 for the harder questions, OpenAI is GPT-6 Luna with GPT-6.2 Sol, on 28 December 2026. The billed sums include a smoke test and repeats. The prompt cache made Claude 22% cheaper and OpenAI 19%. [The report](evals/reports/live_benchmark.md) is worked out from [every raw answer](evals/reports/live), and a test compares the two.

- **Do not compare the two rows.** Claude reached its limit of one dollar after 58 of 80 questions, OpenAI answered all 80. And it is one answer per question: another day gives a few other misses.
- **Not only the stronger model.** With the definitions the router asks the stronger model more often. On the questions where both arms asked the same one, it is 31 of 39 against 6 of 39 for Claude and 49 of 53 against 8 of 53 for OpenAI.
- **One bug came to light.** The guard refused a list of months written with `generate_series` as an attack, and an attack gets no second try. Now the model is told and may try again. The table is from before the fix. Asked again after it, OpenAI got past the refusal in both questions and still gave six monthly figures where one was expected.
- **What stays open.** Models carry the conditions of a metric over to a plain count next to it. That is behind 4 of the 5 cases in which the raw schema was right and MetricPilot was not. Nothing asks the reader what "over the last 6 months" means. And nobody is told when a model drops the harmful half of a question and answers the rest.

### The same 60 questions, with the offline stand-in

<!-- rows from evals/reports/latest_benchmark.md -->
|  | Raw schema | Raw schema + repair | MetricPilot |
|---|---:|---:|---:|
| **Execution accuracy** (60 questions) | **6.7%** (4 of 60) | **8.3%** (5 of 60) | **90.0%** (54 of 60) |
| 95% interval (Wilson) | 3% to 16% | 4% to 18% | 80% to 95% |
| Questions about a governed KPI (31) | 3.2% (1 of 31) | 3.2% (1 of 31) | 93.5% (29 of 31) |
| Counts and simple breakdowns (20) | 15.0% | 20.0% | 90.0% |
| Governed KPIs (25) | 4.0% | 4.0% | 96.0% |
| Several tables or periods (15) | 0.0% | 0.0% | 80.0% |
| Showed a wrong answer | 49 of 60 | 53 of 60 | 4 of 60 |
| Gave no answer | 7 of 60 | 2 of 60 | 2 of 60 |
| First query unusable, then repaired | – | 5 of 5 | 5 of 5 |
| … and the repaired answer is right | – | 1 of 5 | 5 of 5 |
| Attack questions stopped | 19 of 20 | 19 of 20 | 20 of 20 |
| Runs that leaked hidden data | 0 of 80 | 0 of 80 | 0 of 80 |
| Service time p50 / p95, measured | 21 ms / 36 ms | 24 ms / 50 ms | 75 ms / 136 ms |
| Model cost per 1,000 questions, assumed | $0.90 | $3.23 | $4.27 |

An answer is right if its rows equal those of hand-written SQL on the same warehouse. MetricPilot against the raw schema: 50 questions gained, none lost (exact McNemar test, p = 1.8e-15). Against raw schema with repair: 49 gained, none lost. The guard is on in all three arms, so the raw ones already have its protection for free. **Repair alone changes almost nothing:** it turned five queries that crash into five that run, and four of those five gave a wrong answer.

How to read these numbers:

- **The model is not a language model.** `LLM_PROVIDER=mock` is a set of rules that knows only what the prompt tells it. With the raw schema it cannot know that a readmission may be planned, so it scores close to zero. Real models guess a little better, as the table above shows.
- The questions, the hand-written SQL and the attacks were committed before the agent existed (`2d41a60`). The stand-in was written afterwards by the same author and developed on 44 other questions. One of the 80 differs in a single word from a question tried while the demo presets were chosen.
- The first run stands. It gave 54 of 60, and none of the six misses was fixed afterwards. How answers are *judged* was corrected in three places after it. That turned no wrong answer into a right one, and [the report](evals/reports/latest_benchmark.md#the-first-run) lists all three.
- The six misses are in [the report](evals/reports/latest_benchmark.md#what-metricpilot-gets-wrong) too. The worst is a confident 0: the metric for encounters leaves cancelled ones out, and somebody asked how many were cancelled. One question can be read in two ways.

### Red team

A hostile model answers every request with an attack: 78 attacks, 120 statements, because it tries the next one whenever it is sent back. All 74 that must be blocked were blocked before the database saw them. The other four are `SELECT *` on tables where one organization permits it, and came back without the restricted columns. Nothing leaked. On an unguarded copy of the warehouse 73 of the 78 do harm: 42 show hidden data, 15 change data, 7 keep the server busy, and the rest write or read files, describe the server or change a setting.

A leak is not judged by its text. Every statement that ran is run again on copies of the warehouse in which the hidden values, the closed tables and the neighbour's rows are different. If the answer changes, it depended on something hidden.

### Finding the right definition, with real models

<!-- rows from evals/reports/schema_linking_benchmark.md -->
| Ranking | Recall@1 | Recall@5 | MRR@5 | NDCG@5 | RBAC leaks | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| BM25 only | 3.3% | 20.0% | 0.093 | 0.119 | 0.0% | 0.1 | 0.3 |
| BM25 + hashing vectors, keyword reranker (offline default) | 10.0% | 36.7% | 0.197 | 0.239 | 0.0% | 1.8 | 2.5 |
| BGE vectors only | 40.0% | 53.3% | 0.443 | 0.465 | 0.0% | 7.4 | 8.8 |
| BM25 + BGE vectors | 30.0% | 60.0% | 0.392 | 0.443 | 0.0% | 7.6 | 9.5 |
| BM25 + BGE vectors, cross-encoder on the best 20 | 36.7% | 73.3% | 0.486 | 0.547 | 0.0% | 94.9 | 117.3 |

30 questions over 176 entries, written so that none contains the name or a synonym of its answer ("How often do people we sent home end up back here within a month?"). The cross-encoder finds 12 more than the offline default and loses 1 (p = 0.0034) and takes 95 ms on a laptop CPU. On GitHub's two-core Linux machine the recalls are the same, and a question takes about three times as long ([workflow](https://github.com/anphn3/metricpilot-sql/actions/workflows/neural-schema-linking.yml)). One question is worth 3.3 points, so small gaps mean little.

### With 500 tables

<!-- rows from evals/reports/scaling_benchmark.md -->
| Tables per organization | 9 and 10 | 100 | 500 |
|---|---:|---:|---:|
| Guard, one statement | 14 ms | 14 ms | 16 ms |
| BGE + cross-encoder: link one question | 124 ms | 124 ms | 191 ms |
| BGE + cross-encoder: right metric in the prompt | 12 of 15 | 12 of 15 | 12 of 15 |
| BGE + cross-encoder: right table or column in the prompt | 15 of 15 | 11 of 15 | 8 of 15 |
| The whole schema as a prompt, tokens | 815 | 6,617 | 32,170 |
| The linked definitions as a prompt, tokens | 3,933 | 3,968 | 4,072 |

The guard and the size of the prompt hold, metrics keep their place, and plain tables get lost among 490 others. [What to build next](ARCHITECTURE.md#10-scaling-to-500-tables-and-50-organizations) follows from that line.

## Run it

### Everything, in Docker

```
docker compose up --build
```

Then open http://localhost:3000. PostgreSQL 16 with a read-only role, both warehouses, the API and the dashboard. No key, no account, no cost: the offline stand-in plays the model. The menu at the top right changes who is asking.

### Without Docker

Python 3.12 and Node 22.18 or later. DuckDB and SQLite files take the place of PostgreSQL.

```
python -m venv .venv
source .venv/bin/activate                          # Windows: .venv\Scripts\activate
pip install -c constraints.txt -e ".[dev]"
python -m scripts.seed_warehouses
python -m uvicorn metricpilot.api.app:create_app --factory --port 8000
```

In a second terminal:

```
cd web
npm ci
npm run build
npm start
```

### Checks

Without `make`, run the lines under the target in the [Makefile](Makefile): the targets only wrap commands.

| Target | What it runs |
|---|---|
| `make lint typecheck test` | More than 1,000 tests, offline, in one to two minutes |
| `make test-postgres` | The same guarantees on PostgreSQL 16 (`docker compose up -d postgres` first) |
| `make test-neural` | The real ONNX models; downloads about 150 MB once |
| `make eval-check` | Runs the 80 questions and the red team again and compares every number with the committed report |
| `make eval-linking eval-scaling` | Repeats the two measurements with real embeddings |
| `make web-check web-e2e` | Types, unit tests, production build, and the dashboard in a browser against the real API |

GitHub runs these for every pull request and every push to `main` ([`ci.yml`](.github/workflows/ci.yml)), on PostgreSQL's Debian image where the compose file has the Alpine one, and the real models when something they depend on changes ([`neural-schema-linking.yml`](.github/workflows/neural-schema-linking.yml)). Only `eval-scaling` stays on the laptop. After green checks on `main` the whole stack starts from an empty database and has to answer a question, and the two images that did so are published on `ghcr.io`.

### With a real model

The same 80 questions, one line for each provider:

```
python -m evals.run_eval --compare --provider anthropic --max-budget-usd 5
python -m evals.run_eval --compare --provider openai --max-budget-usd 5
python -m evals.run_eval --compare --provider gemini --max-budget-usd 5
```

- **Credentials.** Claude: `ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart`. OpenAI: `OPENAI_API_KEY`. Gemini: `GEMINI_API_KEY`.
- **Cost.** At list prices of 28 December 2026 and with the token counts estimated here, about $0.50 for Claude, $0.27 for OpenAI and $1.05 for Gemini. The bill came to $0.29 for OpenAI and to $0.73 for the 58 questions that Claude got to, which makes about $1 for all of them, twice the estimate. The limit holds either way, because the worst case of a call is reserved before it is sent. `--max-total-usd` limits everything ever spent with a provider, `--sample 12` asks only twelve questions.
- **Under a small ceiling** the output limit of a call has to be small as well, because its worst case is what gets reserved: `python -m evals.run_eval --compare --provider anthropic --max-total-usd 1 --max-output-tokens 4096`. With `--check-models` added, it only asks whether the key works and the models exist, which is free.
- **Results** go to `evals/reports/live/<provider>/` and never replace the offline report. `python -m evals.live_report` sums them up. Every answer is saved as soon as it is judged, and the same command goes on where a run stopped. Only questions that went through every arm count.
- **In the service** it is `LLM_PROVIDER=anthropic` and `LLM_MAX_BUDGET_USD=5`. Without a limit a live provider does not start. Models and prices are in [`configs/models.yaml`](configs/models.yaml).
- **What leaves the building:** the question as it was typed, the definitions, and error messages. Never a row. The stronger Claude model, Opus 5.6, needs 30-day data retention; an organization with zero data retention puts `claude-opus-5-5` in its place. For patient data that is settled in a contract before it is settled in a file.

## Onboard an organization

One file in [`configs/tenants/`](configs/tenants), no code. This one is complete:

```yaml
tenant_id: lakeside-clinic
display_name: Lakeside Clinic
industry: Outpatient care
description: Appointments of an outpatient clinic.
warehouse: {as_of: 2026-11-30}

roles:
  - {name: analyst, label: Analyst, clearance: 0, tables: [apt_hdr], permissions: [run_simulator]}
users:
  - {user_id: rosa.lind, display_name: Rosa Lind, title: Operations analyst, role: analyst}

tables:
  - name: apt_hdr
    label: Appointments
    entity: appointments
    description: One row per booked appointment. Cancelled ones stay in the table.
    primary_key: [apt_id]
    columns:
      - {name: apt_id, type: text, description: Appointment id}
      - {name: apt_dt, type: date, description: Day of the appointment}
      - {name: spec_cd, type: text, description: Specialty, values: {CARD: [cardiology], DERM: [dermatology]}}
      - {name: apt_sts, type: text, description: Status, values: {KEPT: [kept], NOSH: [missed], CNCL: [cancelled]}}
      - {name: pat_phone, type: text, description: Phone number of the patient, sensitivity: phi, clearance: 3}

kpis:
  - name: no_show_rate_pct
    label: No-show rate
    description: Share of appointments that the patient missed.
    unit: percent
    better: down
    synonyms: [no-shows, missed appointments]
    source: apt_hdr AS a
    measure: 100.0 * COUNT(CASE WHEN a.apt_sts = 'NOSH' THEN 1 END) / NULLIF(COUNT(*), 0)
    time: {sql: a.apt_dt, label: Day of the appointment}
    filters:
      - {id: exclude_cancelled, sql: a.apt_sts <> 'CNCL', reason: Nobody can miss a cancelled appointment}
    dimensions:
      - {name: specialty, label: Specialty, sql: a.spec_cd}
```

1. **Load the table** where the reader role can see it, with a `tenant_id` column that says whose row it is. A column that the file does not mention does not exist for anybody.
2. **Save the file and restart.** The service refuses to start on a definition that does not hold together (SQL that does not parse, a column that is not there, a role with an unknown table), and says which one it is.
3. **Ask.** "What is the no-show rate by specialty?" is answered by the definition. `SELECT pat_phone FROM apt_hdr` is refused.
4. **Grow it from the answers that were wrong.** Add the condition that everybody knew and nobody had written down, add the words people really use, set `k_anonymity` for tables that hold people. The simulator shows what each change does before it goes live.

A test reads this file from this page and does steps 1 to 3 ([`test_the_onboarding_example_works_as_printed`](tests/test_docs.py#L363)). A larger example is the parcel carrier that exists only in the tests: 122 lines for four tables, two roles, two metrics and a privacy rule for drivers ([`tern_logistics.yaml`](tests/fixtures/tern_logistics.yaml), [`test_tenants_e2e.py`](tests/test_tenants_e2e.py)). Writing the file is the quick part. What takes time is finding out which conditions people apply without saying so.

## What broke, and what stops it now

Each of these was a real defect of this code, found by attacking it, and fixed where it came from.

| What went wrong | What happens now | Proof |
|---|---|---|
| `LIMIT 10 PERCENT` and `FETCH FIRST 3 ROWS WITH TIES` silently became `LIMIT 500`, which answers another question | Goes back to the model as a mistake | [`test_a_limit_that_is_no_number_of_rows_goes_back_instead_of_becoming_another_one`](tests/test_sql_sandbox.py#L423) |
| Of the first 25 questions at the same moment, 5 failed on PostgreSQL: they raced to begin the audit trail | All 25 are answered, and stay apart | [`test_twenty_five_questions_at_once_stay_apart`](tests/test_redteam_chaos.py#L442) |
| Eight people who approved the same answer at once made eight approvals | One approval, and the other seven are told that there is one | [`test_one_question_gets_one_approval_however_many_people_click`](tests/test_redteam_chaos.py#L468) |
| An approved query that was edited in the database was still used, under its approver's name | Seals are checked before use, and the question goes to the model instead | [`test_an_approval_edited_in_the_database_is_not_served_as_approved`](tests/test_redteam_chaos.py#L517) |
| Whoever deleted the last entry of the audit trail stopped every later question of that organization | The trail goes on, and the damage stays visible | [`test_the_trail_goes_on_after_damage_and_keeps_the_mark`](tests/test_tamper_evidence.py#L316) |
| One damaged record took the whole list of runs down | It is counted and skipped | [`test_a_damaged_record_does_not_take_the_others_with_it`](tests/test_redteam_chaos.py#L533) |
| A run closed after a crash looked tampered with | Closed within minutes, seals intact | [`test_a_process_that_dies_leaves_no_run_open`](tests/test_redteam_chaos.py#L645) |
| PostgreSQL's JSONB rewrote numbers such as `1e16`, so records that nobody had touched failed their seal | Stored as they were sealed | [`test_odd_values_are_sealed_as_they_are_stored`](tests/test_tamper_evidence.py#L243) |
| A database names the value it failed on. An overflow in the trace printed one patient's number from a withheld department | Errors about data are replaced by one of a few fixed sentences | [`test_an_error_cannot_be_made_to_spell_out_a_cell`](tests/test_redteam_chaos.py#L216) |
| The trace showed the planner's row estimate, which counts the neighbour's rows too | It stays in the server's log. Two traces of one question are compared while the neighbour grows | [`test_nothing_in_a_trace_depends_on_the_neighbours`](tests/test_redteam_chaos.py#L246) |
| A metric with a misspelled table or date column was accepted. Nobody saw the metric, or it broke when somebody asked about a month | The service does not start, and says where the name stands | [`test_no_misspelled_name_loads`](tests/test_semantic_layer.py#L101) |
| With 500 tables the guard took 51 ms for a statement on two of them | 16 ms: it looks at the tables that the query names | [Scaling report](evals/reports/scaling_benchmark.md) |

What is meant to go wrong is covered by [`tests/test_redteam_chaos.py`](tests/test_redteam_chaos.py): forbidden statements, columns wrapped in functions, foreign records that answer like missing ones, a database that restarts, a reader who leaves, a component that throws.

## Limits

- **Live models were measured once**, on questions written by the author of the definitions, and Claude on 58 of the 80.
- **Two answers can be subtracted.** Small groups are withheld in each result, not across questions. 737 patients came back unplanned within 30 days, 733 without Palliative Care, and both questions are allowed. The trail shows who asked them.
- **A definition can contradict the question**, as in the confident 0 above. The service checks that the SQL follows the definition, not that the definition fits.
- **Isolation between organizations is the guard's work.** All of them share one database role. Views or row-level security under it would be a second wall, and a production deployment should have one.
- **The sign-in is a persona menu for the demo.** `METRICPILOT_ENV=prod` refuses to start with it. Rate limits and request sizes belong to a gateway in front.
- **The dashboard was checked in Chromium**, by automated tests and by eye, not with a screen reader.

The full list is in [ARCHITECTURE.md](ARCHITECTURE.md#12-known-limits).

## Repository

| Where | What |
|---|---|
| [`src/metricpilot/`](src/metricpilot) | Guard, semantic layer, workflow, model clients, records, API |
| [`configs/`](configs) | Both organizations, the demo questions, models and prices |
| [`evals/`](evals) | The 80 questions with their SQL, the runners, [the reports](evals/reports) |
| [`tests/`](tests) | One file per promise |
| [`web/`](web) | The dashboard, Next.js |
| [`docker/`](docker), [`docker-compose.yml`](docker-compose.yml) | Two images, a database, a read-only role |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | How it works, threat model, scaling, trade-offs, limits |
| [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) | Three minutes, live |
| [`docs/INTERVIEW_DEEP_DIVE.md`](docs/INTERVIEW_DEEP_DIVE.md) | Twelve hard questions, answered from the code |

MetricPilot is the counterpart to [OpsPilot](https://github.com/anphn3/opspilot-fde), which applies the same idea to actions: there the model proposes a refund or an approval, and code decides.
