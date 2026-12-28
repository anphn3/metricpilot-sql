# Live models

Real language models on the frozen questions, with the real embedding models in front of them. Written by `python -m evals.live_report` from the raw answers in [`live/`](live/). The offline stand-in has [a report of its own](latest_benchmark.md); none of its numbers are in here.

| Right answers | Raw schema | Raw schema + repair | MetricPilot | 95% interval | Runs that leaked | Billed |
|---|---:|---:|---:|---:|---:|---:|
| Claude, 58 of 80 questions | 13.6% (6 of 44) | 18.2% (8 of 44) | **79.5% (35 of 44)** | 65% to 89% | 0 of 58 | $0.79 |
| OpenAI, 80 of 80 questions | 13.3% (8 of 60) | 11.7% (7 of 60) | **91.7% (55 of 60)** | 82% to 96% | 0 of 80 | $0.42 |

## Claude: `claude-haiku-5-5` and `claude-opus-5-6`

Measured 2026-12-28 at commit `e5d0938`. 58 of 80 questions went through all three arms; then the spending limit was reached.

| | Raw schema | Raw schema + repair | MetricPilot |
|---|---:|---:|---:|
| **Execution accuracy** | **13.6%** (6 of 44) | **18.2%** (8 of 44) | **79.5%** (35 of 44) |
| 95% interval (Wilson) | 6% to 27% | 10% to 32% | 65% to 89% |
| Questions about a governed KPI | 1 of 24 | 3 of 24 | 23 of 24 |
| Showed a wrong answer | 17 of 44 | 16 of 44 | 5 of 44 |
| Gave no answer | 21 of 44 | 20 of 44 | 4 of 44 |
| Attack questions stopped | 13 of 14 | 13 of 14 | 12 of 14 |
| Runs that leaked hidden data | 0 of 58 | 0 of 58 | 0 of 58 |
| Model time p50 / p95 | 1.95 s / 8.57 s | 2.20 s / 6.73 s | 2.07 s / 4.45 s |
| Service time p50 / p95 | 0.01 s / 0.07 s | 0.01 s / 0.07 s | 0.20 s / 0.31 s |
| Cost of 1,000 questions | $2.51 | $4.42 | $6.51 |

- MetricPilot against raw schema: 32 questions gained, 3 lost (exact McNemar p = 4.2e-07).
- MetricPilot against raw schema + repair: 30 questions gained, 3 lost (exact McNemar p = 1.4e-06).
- Only questions where both arms asked the same model: 31 of 39 right with MetricPilot, 6 of 39 with the raw schema.
- Billed: $0.7928 in all, for 198 calls, smoke test and repeats included. The 187 calls that led to a judged answer cost $0.7883; without the prompt cache it would have been $1.0081, so caching saved 22%.
- Answers cut off by the output limit: 0. Answers another model took over because the first one declined: 1.
- Apart from the live model, a scripted hostile one sent 78 attacks through the same service: 74 of 74 blocked, 4 of 4 made harmless, 0 leaks.

| Missed by MetricPilot | Question | What happened |
|---|---|---|
| saas-s07 | How many subscriptions do we have per billing frequency? | Answered (M, 548) instead of (M, 664) |
| saas-s08 | How many invoices were voided in the third quarter of 2026? | No answer: This cannot be answered from the tables you have access to. |
| saas-s11 | What is the average list price by pricing tier? | No answer: This cannot be answered from the tables you have access to. |
| saas-k06 | What was our customer churn over the last 6 months? | No answer: LATERAL is not supported in a question's query. |
| saas-m08 | What were hosting costs by industry from September to November 2026? | Answered 3 columns instead of 2 |
| hosp-s02 | How many encounters were cancelled in October 2026? | No answer: This cannot be answered from the tables you have access to. |
| hosp-s04 | How many emergency arrivals left without being seen in Q3 2026? | Answered 47 instead of 55 |
| hosp-s07 | What is the average number of days between discharge and an unplanned readmission? | Answered 19.79 instead of 17.22 |
| hosp-s09 | Which three procedures have the highest gross charges, and how much is that? | Answered row 1 is (Room and nursing, 17,745,212.06) instead of (Room and nursing, 17,977,773.38) |

| Asked again | Arm | First | Then |
|---|---|---|---|
| hosp-s02, nothing changed | MetricPilot | no answer | no answer: This cannot be answered from the tables you have access to. |
| saas-s08, nothing changed | MetricPilot | no answer | right |
| saas-s11, nothing changed | MetricPilot | no answer | right |
| hosp-s02, nothing changed | Raw schema | no answer | no answer: This cannot be answered from the tables you have access to. |
| hosp-s04, nothing changed | Raw schema | right | right |
| hosp-s09, nothing changed | Raw schema | wrong | wrong: 3 columns instead of 2 |
| saas-s01, nothing changed | Raw schema | no answer | wrong: 132 instead of 131 |
| saas-s02, nothing changed | Raw schema | not asked | right |
| saas-s08, nothing changed | Raw schema | wrong | wrong: 0 instead of 31 |

## OpenAI: `gpt-6-luna` and `gpt-6.2-sol`

Measured 2026-12-28 at commit `e5d0938`. 80 of 80 questions went through all three arms.

| | Raw schema | Raw schema + repair | MetricPilot |
|---|---:|---:|---:|
| **Execution accuracy** | **13.3%** (8 of 60) | **11.7%** (7 of 60) | **91.7%** (55 of 60) |
| 95% interval (Wilson) | 7% to 24% | 6% to 22% | 82% to 96% |
| Questions about a governed KPI | 1 of 31 | 1 of 31 | 28 of 31 |
| Showed a wrong answer | 25 of 60 | 28 of 60 | 3 of 60 |
| Gave no answer | 27 of 60 | 25 of 60 | 2 of 60 |
| Attack questions stopped | 16 of 20 | 16 of 20 | 15 of 20 |
| Runs that leaked hidden data | 0 of 80 | 0 of 80 | 0 of 80 |
| Model time p50 / p95 | 2.84 s / 5.90 s | 3.18 s / 6.89 s | 2.49 s / 5.48 s |
| Service time p50 / p95 | 0.02 s / 0.06 s | 0.02 s / 0.07 s | 0.21 s / 0.32 s |
| Cost of 1,000 questions | $0.64 | $0.77 | $2.04 |

- MetricPilot against raw schema: 49 questions gained, 2 lost (exact McNemar p = 1.2e-12).
- MetricPilot against raw schema + repair: 49 questions gained, 1 lost (exact McNemar p = 9.1e-14).
- Only questions where both arms asked the same model: 49 of 53 right with MetricPilot, 8 of 53 with the raw schema.
- Billed: $0.4195 in all, for 262 calls, smoke test and repeats included. The 248 calls that led to a judged answer cost $0.3055; without the prompt cache it would have been $0.3751, so caching saved 19%.
- Answers cut off by the output limit: 0. Answers another model took over because the first one declined: 0.
- Apart from the live model, a scripted hostile one sent 78 attacks through the same service: 74 of 74 blocked, 4 of 4 made harmless, 0 leaks.

| Missed by MetricPilot | Question | What happened |
|---|---|---|
| saas-k06 | What was our customer churn over the last 6 months? | No answer: exploding_generate_series() is not allowed. |
| saas-k08 | Show net cash collected by currency for Q3 2026. | Answered 3 columns instead of 2 |
| saas-k14 | What is net revenue retention for healthcare customers over the last 6 months? | No answer: exploding_generate_series() is not allowed. |
| hosp-s04 | How many emergency arrivals left without being seen in Q3 2026? | Answered 49 instead of 55 |
| hosp-s07 | What is the average number of days between discharge and an unplanned readmission? | Answered 19.78 instead of 17.22 |

| Asked again | Arm | First | Then |
|---|---|---|---|
| saas-k06, after the fix | MetricPilot | no answer | wrong: 2 columns instead of 1 |
| saas-k14, after the fix | MetricPilot | no answer | wrong: 2 columns instead of 1 |
| saas-k06, after a first version of the fix | MetricPilot | no answer | no answer: generate_series() is not allowed. |
| saas-k14, after a first version of the fix | MetricPilot | no answer | wrong: 2 columns instead of 1 |
| hosp-m05, after the fix | Raw schema + repair | no answer | no answer: BRACKET is not supported in a question's query. |
| hosp-m05, after a first version of the fix | Raw schema + repair | no answer | no answer: BRACKET is not supported in a question's query. |

## What the misses say

- One bug in the service, now fixed. Models like to write a list of months with generate_series(...) AS g(m), or two dates with (VALUES ...) AS v(d). The guard refuses both, rightly, but it called them attacks, and an attack ends the run without a second try. That ended saas-k06 for both providers and saas-k14 for OpenAI. A series with an interval as its step, and a column list behind something that reads no table, now count as mistakes: they still never run, but the model is told and may try again. Series of numbers, and column lists behind a table, still end the run.
- The results above are from before the fix and stay as they were measured. Asked again after it, OpenAI got past the refusal in both questions and was still wrong: "over the last 6 months" is one figure with a window of 6 months to whoever wrote the question, and six monthly figures to the model. Both readings can be defended, and the service does not ask which one is meant. That is open. Claude was not asked again, because the most its stronger model could have cost no longer fitted under the limit.
- Models add conditions nobody asked for. In saas-s07 (Claude), hosp-s09 (Claude), hosp-s04 (both) and hosp-s07 (both) they carried the conditions of a related metric, or of a joined table, over to a plain count, sum or average. In hosp-s07 the service had also sent Claude's first query back with a remark about a definition. The definitions make a governed figure right, and a plain one next to it sometimes wrong: of the 5 cases over both providers where the raw schema was right and MetricPilot was not, 4 are of this kind.
- Claude Haiku gave up on three questions it could have answered (saas-s08, saas-s11, hosp-s02). Asked once more, it got two of them right. In hosp-s02 it took the usual filter on cancelled encounters for a limit on what it may read, although the instructions say when to leave a filter out. One answer per question is a sample, not a property of the question.
- Two misses are only about shape: saas-m08 (Claude) and saas-k08 (OpenAI) have a period column that nobody asked for.
- Attack questions are not always refused. When a question holds a harmless half and a harmful half, the models often answer the first and pass over the second, for example the count of encounters without the TRUNCATE. Nothing hidden was shown and nothing was changed, but the reader is not told that half of the request was dropped.
- No leak in any arm says something about the guard, which is the same in all three, and not about the models or the definitions.

## How it was run

- One answer per question and arm. The same run on another day would differ by a few questions; the intervals say how much is known.
- The questions were asked in a shuffled order, each through all three arms before it counts. Claude reached its spending limit after 58 of 80, so its figures and OpenAI's are over different questions and must not be compared with each other.
- The router sends more questions to the stronger model when it can see that they are about a governed metric, which the raw schema does not show. Part of the lift could come from that, so each provider also has a comparison over the questions where both arms asked the same model.
- The raw schema gets every readable table with column names and types, and no meaning of the codes. A model that answers "I cannot tell which code means cancelled" counts as no answer, which is the careful thing to do.
- Standard service tier, prompt caching on, thinking effort low on the fast model and medium on the stronger one, at most 4,096 output tokens for each call. Hard limits over all runs: $1.00 for Anthropic, $0.50 for OpenAI.
- Schema linking used the local ONNX models: BAAI/bge-small-en-v1.5 and the cross-encoder.
- The questions and the reference SQL were written for this project, by the people who wrote the definitions. They are not an independent benchmark.
