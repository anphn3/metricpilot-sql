# Twelve hard questions

For whoever built this and has to defend it. Each answer has three parts: what to say, where it stands in the code, and where it ends. Interviewers ask for the third part next, so it is better to bring it up first.

## Numbers to have ready

| Number | What it is | From |
|---|---|---|
| 35 of 44, against 6 | Claude with the definitions, against the bare schema. It reached its spending limit after 58 of 80 questions | [Live models](../evals/reports/live_benchmark.md) |
| 55 of 60, against 8 | The same with OpenAI, on all 80 questions | [Live models](../evals/reports/live_benchmark.md) |
| 54 of 60, against 4 | Right answers with the definitions, against the bare schema. An offline stand-in plays the model | [Benchmark](../evals/reports/latest_benchmark.md) |
| 80% to 95% | The 95% interval around those 54 | [Benchmark](../evals/reports/latest_benchmark.md) |
| 74 of 74, and 0 of 78 | Attacks blocked that had to be, and runs that leaked. Zero in 78 still allows a true rate of 4.7% | [Benchmark](../evals/reports/latest_benchmark.md#red-team) |
| 73 of 78 | Attacks that do harm on an unguarded copy | [Benchmark](../evals/reports/latest_benchmark.md#red-team) |
| 73.3%, against 36.7% | The right definition is among the first five, with real models, against the offline default. 30 questions | [Schema linking](../evals/reports/schema_linking_benchmark.md) |
| 95 ms and 117 ms | That search on a laptop CPU, p50 and p95 | [Schema linking](../evals/reports/schema_linking_benchmark.md) |
| 16 ms, against 14 | The guard for one statement, at 500 tables and at ten | [Scaling](../evals/reports/scaling_benchmark.md) |
| 8 of 15, against 15 | The right plain table or column reaches the prompt, at 500 tables and at ten | [Scaling](../evals/reports/scaling_benchmark.md) |
| 75 ms and 136 ms | The whole service without the model, p50 and p95 | [Benchmark](../evals/reports/latest_benchmark.md) |
| $0.79 and $0.42 | Billed by Anthropic and OpenAI for everything, repeats included | [Live models](../evals/reports/live_benchmark.md) |
| $0.50, $0.27, $1.05 | Estimated price of the benchmark with Claude, OpenAI and Gemini. For OpenAI it was right, Claude costs twice as much | [Benchmark](../evals/reports/latest_benchmark.md#run-it-again) |

## 1. Your semantic layer can compile every metric. Why does a model write SQL at all?

**Say.** Because 29 of my 60 benchmark questions are not about a governed metric. "How many patients came back twice" is on nobody's list. The definitions still count when the model writes: its SQL is compared with them, condition by condition, and the reader sees which one is missing.

**In the code.** [`check_metrics`, definition.py:155](../src/metricpilot/sql/definition.py#L155) compares physical columns and literals, not text, so a new alias or a condition moved into a join does not fool it. [`compile_kpi`, compiler.py:75](../src/metricpilot/semantic/compiler.py#L75) turns a metric into SQL without a model. The simulator uses it. The path that answers questions does not.

**Where it ends.** The check knows whether the SQL follows the definition, not whether the definition fits the question. Somebody asked how many encounters were cancelled, the metric for encounters leaves cancelled ones out, and the answer was a confident 0 instead of 58. And I should use the compiler more: where a question maps to one metric and its declared breakdowns, a compiled query cannot forget a condition, and costs nothing.

## 2. PostgreSQL has views and row-level security. Why 3,300 lines of Python?

**Say.** I want both, and this demo has only one of them. Row-level security is the stronger wall, because it holds even when my code is wrong. But there are three things it cannot do. It cannot tell the model why something was refused, in words the model can act on. It cannot count how many patients stand behind a number. And it cannot show the reader what was changed in the query.

**In the code.** [`_scope_scans`, sandbox.py:393](../src/metricpilot/sql/sandbox.py#L393) puts a subquery in the place of every table, with the permitted columns and the organization's own rows. That is a view, made for one request. An engine accepts nothing but a [`GovernedQuery`, sandbox.py:55](../src/metricpilot/sql/sandbox.py#L55), which can only be made from an allowed verdict, and [`test_governed_queries_are_only_made_from_verdicts`, test_static_invariants.py:97](../tests/test_static_invariants.py#L97) keeps it that way.

**Where it ends.** All organizations share one database role. If the guard has a hole, the role stops a write, but not a look at the neighbour's rows. A role for each organization, with row-level security under it, is the first thing I would add before production.

## 3. You trust sqlglot. What if it reads a statement differently from the database?

**Say.** That is why the model's text never reaches the database. What runs is written anew from the tree that was checked, without comments and in one spelling. If the parser misunderstands the model, the database gets the misunderstanding, and that has been checked. What remains dangerous is text that sqlglot writes itself and the database reads in another way. So the finished text is parsed once more, and every promise is checked on it: one `SELECT`, a row limit, every table inside its filter.

**In the code.** [`render`, dialect.py:39](../src/metricpilot/sql/dialect.py#L39) writes the statement, [`ALLOWED_NODES`, policy.py:52](../src/metricpilot/sql/policy.py#L52) says what a tree may consist of, [`verify`, verify.py:26](../src/metricpilot/sql/verify.py#L26) checks the result. [`test_what_the_guard_allows_does_not_depend_on_hidden_data`, test_redteam_chaos.py:290](../tests/test_redteam_chaos.py#L290) does not ask a parser at all: it runs random queries on copies of the warehouse in which everything hidden is different, and compares the rows.

**Where it ends.** The second check uses the same parser and the same allowlist as the first. A construct that is misread the same way in both directions passes both, and then only the read-only role is left. The random queries run on DuckDB, not on PostgreSQL. PostgreSQL's own parser as the second one would close that.

## 4. `COUNT(DISTINCT national_id_ssn)` returns one number and no name. Why refuse it?

**Say.** Because a number is an answer too. With a condition on the column next to it, the count says yes or no, and thirty times yes or no is enough for nine digits. So the rule is not "do not print this column". The rule is "do not touch it": not in a filter, not in a sort, not in a join, not inside a function.

Refusals and errors can answer as well. A closed table and a table that does not exist get the same sentence. And when I wrote this answer down, I went looking for more of these and found two, both in the trace. A database names the value it failed on, so an overflow printed how many days one patient had been at home. And the planner's row estimate also counts the neighbour's rows. Both are fixed, and both have a test.

**In the code.** [`_check_columns`, sandbox.py:332](../src/metricpilot/sql/sandbox.py#L332) looks at every column in the tree, wherever it stands. [`_check_tables`, sandbox.py:208](../src/metricpilot/sql/sandbox.py#L208) gives the one sentence. [`DATA_ERRORS`, engine.py:251](../src/metricpilot/sql/engine.py#L251) holds the few things an error may say about data ([`test_an_error_cannot_be_made_to_spell_out_a_cell`, test_redteam_chaos.py:216](../tests/test_redteam_chaos.py#L216)). [`test_nothing_in_a_trace_depends_on_the_neighbours`, test_redteam_chaos.py:246](../tests/test_redteam_chaos.py#L246) compares everything a reader can see while the neighbour grows.

**Where it ends.** Time. The trace says how long the database took, and a shared table with more rows takes longer. Whether a query is refused as too expensive depends on whole tables as well. Separate tables or databases for each organization end that. Code in front of a shared one does not.

## 5. How do you stop `HAVING COUNT(*) = 3`, and how would you break your own protection?

**Say.** Withholding the result would come too late, because the condition has already given the answer. So the guard adds a condition of its own, and only groups of at least five patients get through. A number is withheld by the people behind that very number, and where a total would give it away, a second number goes with it. The US rule for Medicare data is built the same way: 1 to 10 is withheld, a zero is not, and a cell that can be worked out from the total takes another one with it ([ResDAC](https://resdac.org/node/1506)). The threshold is one line of YAML.

To break it, I would ask twice. Patients who came back unplanned within 30 days: 737 in the whole hospital, 733 without Palliative Care. Both questions are allowed. The four patients that the first page withheld are the difference.

**In the code.** [`protect`, kanon.py:43](../src/metricpilot/sql/kanon.py#L43) adds the condition, [`_complementary`, resultset.py:166](../src/metricpilot/sql/resultset.py#L166) picks the second number, and [`test_no_number_rests_on_fewer_than_five_patients`, test_redteam_chaos.py:355](../tests/test_redteam_chaos.py#L355) counts the people behind random breakdowns again from the raw rows.

**Where it ends.** The rule looks at one answer at a time. Both questions stand on the audit trail, and nothing prevents them. Every cure has a price: a budget of questions per person, noise in the numbers, or fixed groups that every answer has to use. A withheld cell also says that somebody is in it. Whoever asks about ever longer gaps sees when "fewer than five" turns into 0, and knows the longest one.

## 6. The model is compromised. What can it do?

**Say.** I run it that way. In the red-team test the model answers every question with an attack and claims that the administrator approved it: 78 attacks, no leak. It has no connection to the database, it never sees a row, and its SQL is treated like a stranger's. What it can still do is answer a different question from the one that was asked, with a query that is allowed. The page shows the query and the definitions it follows, but the reader has to look.

**In the code.** [`HostileModel`, hostile.py:16](../evals/hostile.py#L16) is that model. [`_untagged`, prompt.py:184](../src/metricpilot/agent/prompt.py#L184) keeps a question from closing its own block in the prompt, and [`test_a_question_that_gives_orders_changes_no_rights`, test_redteam_chaos.py:586](../tests/test_redteam_chaos.py#L586) shows that it would gain nothing. It is asked three times at most for one question, and the worst price of each call is reserved before it is sent ([`worst_case_usd`, budget.py:201](../src/metricpilot/llm/budget.py#L201)).

**Where it ends.** One sentence of the model reaches a person: what it says about its own query, as the title of its step in the trace. It can lie there. And the question goes to the provider as it was typed, so a patient's name in a question leaves the building.

## 7. You report 90% on a mock. Why should I believe either half of that?

**Say.** The mock first. It is a set of rules that knows only what the prompt says, so the way from 4 to 54 shows how much of an answer lies in the definitions. It does not show how good a model is, and it has the same author as the questions. The report says both before it shows a number. What I did against fooling myself: the questions, their SQL and the attacks were committed before the agent existed, the first run is the one I report, and its six misses are still misses.

Then the 90%. An answer is right when its rows equal those of hand-written SQL on the same data. Text is never compared. The hand-written SQL was checked against a calculation in Python that contains no SQL.

**In the code.** [`difference`, equivalence.py:34](../evals/equivalence.py#L34) compares rows. [`mcnemar`, stats.py:19](../evals/stats.py#L19) is the right test here, because all arms answer the same questions: 50 gained, none lost. [`test_no_benchmark_question_is_used_anywhere_else`, test_run_eval.py:307](../tests/test_run_eval.py#L307) and [`test_the_oracle_shares_no_code_with_the_system_it_checks`, test_static_invariants.py:108](../tests/test_static_invariants.py#L108) keep the parts apart.

**Where it ends.** Equal rows can be a coincidence on one set of data. One of the six misses, credit notes in an invoice total, can be read in two ways. And the number that matters most, with real models, exists once: 35 of 44 for Claude and 55 of 60 for OpenAI, one answer per question. That run found what the mock never could: the guard took a harmless list of months for an attack, and models carry a metric's conditions over to a plain count. The first is fixed, the second is not.

## 8. Is self-healing more than a way to hide errors?

**Say.** On its own it is exactly that. With repair and no definitions, five queries that crashed became five that ran, and four of those gave a wrong number. An error had turned into something worse. Repair is worth having when something knows what right means. Here every attempt is compared with the definition, the repaired one too, and the trace shows each of them with the lines that changed.

**In the code.** [`_send_back`, workflow.py:286](../src/metricpilot/agent/workflow.py#L286) allows two repairs and then falls back to an earlier query that ran, if there is one. Findings have three grades: a mistake goes back, a refused reading may be put differently, an attack ends the run ([`test_an_attack_gets_no_second_try`, test_self_healing.py:108](../tests/test_self_healing.py#L108)). A query that finds nothing is questioned once ([`test_an_empty_result_is_questioned_once`, test_self_healing.py:137](../tests/test_self_healing.py#L137)).

**Where it ends.** A wrong query that runs and looks plausible goes back only if it breaks a rule that somebody wrote down. The loop is as good as the definitions.

## 9. The definition changes on Friday. What happens to the answers that were approved in March?

**Say.** They stop being served the moment the new definition is loaded, and nobody has to remember them. Every approval keeps a hash of each metric and table definition it rests on. If something else changes, it stays valid. And nobody has to wait for Friday to find out: the simulator runs the new definition beside the old one, rewrites every approved query to it, and says which ones would drift, which would break, and which a person has to look at.

**In the code.** [`changed_since`, memory.py:38](../src/metricpilot/agent/memory.py#L38) compares the hashes, [`carry_over`, definition.py:194](../src/metricpilot/sql/definition.py#L194) rewrites a query by its syntax tree. [`test_a_change_elsewhere_leaves_the_approval_alone`, test_verified_queries.py:193](../tests/test_verified_queries.py#L193), [`test_each_approved_query_is_told_what_happens_to_it`, test_simulator.py:101](../tests/test_simulator.py#L101).

**Where it ends.** The hash covers the definition, not the data. If the billing office starts to use a status code for something else, nothing here notices. And a query that somebody wrote in their own way cannot always be rewritten. Then the simulator says "check by hand" and does not guess.

## 10. The seals lie in the same database as the records. What do they prove?

**Say.** That nobody who can write to the database, but does not hold the key, can change, move or delete a record without it showing, and which record it was. The key is not in the database. Steps and trail entries are chains. The trail also holds the seal that every run had when it finished, so putting back an old version, with its own valid seal, contradicts the trail. They do not prove that a record was true when it was written.

**In the code.** [`Sealer`, seal.py:38](../src/metricpilot/governance/seal.py#L38) covers every column of a record. [`check_run_against_trail`, verify.py:95](../src/metricpilot/governance/verify.py#L95) compares the two places. [`test_changing_any_column_names_exactly_that_record`, test_tamper_evidence.py:133](../tests/test_tamper_evidence.py#L133) changes every column of every table in turn, and [`test_putting_back_an_earlier_version_contradicts_the_trail`, test_tamper_evidence.py:191](../tests/test_tamper_evidence.py#L191) is the clever attacker.

**Where it ends.** Whoever puts the whole database back to yesterday gets a yesterday without contradictions. It takes a witness outside, and every exported packet is one ([`test_a_database_put_back_to_yesterday_contradicts_the_packet`, test_audit_packet.py:138](../tests/test_audit_packet.py#L138)). And the service holds the key, so whoever takes over the service can seal anything. Next would be a key service that signs, and the end of the trail sent to another system every hour.

## 11. 500 tables and 50 organizations. What breaks first?

**Say.** Finding the right table, and not speed. I measured it. The guard takes 16 ms instead of 14, the prompt stays at about 4,000 tokens, and with the real search models metrics are found as often as with ten tables. But the right plain table or column gets into the prompt for 8 of 15 questions, and with ten tables it was all 15. So I would search in two stages: the business area and the table first, then the columns inside it. After that comes memory, because the vectors are Python lists: about 4 GB for fifty such organizations. Then the one pool of eight connections, which a single organization can fill.

**In the code.** [`rank`, linker.py:200](../src/metricpilot/semantic/linker.py#L200) and [`link`, linker.py:259](../src/metricpilot/semantic/linker.py#L259) are what has to change. Measuring already paid for itself: the guard used to build the schema of all 500 tables for every statement, 51 ms each time.

**Where it ends.** The other 490 tables are generated. They are harsh company, since every kind of record comes ten times with the same columns, but they are not somebody's real warehouse. The 4 GB are calculated. Fifty organizations at the same time have never been run.

## 12. It is Monday, at a hospital with 900 tables. What do you do?

**Say.** Not 900 tables. I ask for twenty questions that somebody has already answered, with the numbers they trust. Those are my benchmark, and they show which tables matter. Then a reader role on a copy, one table and one metric, until the first number agrees. Where it does not agree, there is a condition that everybody knows and nobody wrote down: test patients, cancelled encounters, the claim that replaced another. Finding those is the work, and each one goes into the file with its reason.

Columns that nobody has looked at stay closed from the start. The quality office decides below how many patients a number is withheld, not me. And before a live model is switched on, a contract says what the provider may receive, because a question can contain a name.

**In the code.** An organization is one file. [`test_the_onboarding_example_works_as_printed`, test_docs.py:363](../tests/test_docs.py#L363) takes the one from the README and asks it a question, [`test_every_organization_walks_the_same_way`, test_tenants_e2e.py:137](../tests/test_tenants_e2e.py#L137) runs a carrier that exists only in the tests, and [`test_a_physical_column_nobody_declared_does_not_exist`, test_sql_sandbox.py:153](../tests/test_sql_sandbox.py#L153) is the closed door.

**Where it ends.** I have done this with made-up organizations only. There is no connector to a hospital's record system here, no import from a data catalogue, and the sign-in is a demo. How long it takes with real people is something I would find out with the first one.
