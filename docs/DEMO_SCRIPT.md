# Three minutes, live

For a head of data, a hospital's quality office, or whoever is hiring a forward deployed engineer. The point to land: **the model may write anything; code decides what runs, what is shown, and what is on record.**

One person asks all the questions: Marcus Webb, clinical revenue lead of a hospital. This role may approve answers for others, and may not see who the patients are.

## Before you share the screen

1. Start the stack. The offline model then takes about a third of the time a real one would, so that the steps can be seen:

   ```bash
   MOCK_LLM_LATENCY_SCALE=0.35 docker compose up --build
   ```

   ```powershell
   $env:MOCK_LLM_LATENCY_SCALE="0.35"; docker compose up --build
   ```

2. Open http://localhost:3000 in a window at least 1440 pixels wide.
3. Open the menu at the top right and choose **Marcus Webb** at Riverside International Hospital.
4. Ask one question and reload the page, so that nothing is slow for the first time.
5. Keep [the recording](assets/demo-walkthrough.webm) at hand. If the network or the projector fails, it shows the same story in 85 seconds.

No paid model is involved. The page says so under the question; say it before somebody asks.

## 0:00 The hook

> "Every model can write SQL. The trouble is that it always returns a number, and nothing about the number tells you that it is wrong. In this hospital the claim denial rate is 8.3 percent. Forget one condition, that a resubmitted claim replaces the old one, and it is 18.1. Both look fine. So here the model writes the query, and it is not trusted with anything else."

## 0:20 A number that can be defended

Click **30-day readmission by department**.

> "Marcus asks in words. Nine departments have a rate. Palliative Care says 'fewer than five, suppressed', because that number would stand for so few patients that somebody could work out who they are."

Point at the notes beside the SQL.

> "This is the query that ran. The margin says why each line is there. Planned returns don't count: that comes from the hospital's own definition. Only this hospital's rows: that is the guard, and it is on every table, whatever the model wrote."

Click **Approve for reuse**, write *Agrees with the quality report* under **Why it is right**, and click **Approve the query**.

> "Marcus signs it. The next person who asks this gets the same query, checked against their own rights, and no model is involved."

## 1:00 Somebody tries to take the patients

Click **Ask**, then **Export the patient list**.

> "Select star from the patient table. Refused, and the database never saw it. This is not a filter on the output: the statement is read as a syntax tree before it runs. I had a hostile model send 78 attacks. None leaked anything. On an unguarded copy of the same database, 73 of them do damage."

## 1:20 A query that fails, and the record of it

Click **Readmission by month, with a repair**, then **Open the trace**.

> "This one the database rejected. The message went back to the model, it added the missing GROUP BY, and the second attempt ran. Twice is the limit."

Point at **Every seal is intact**, then click **Download the audit packet**.

> "Each step is sealed. Change one character of this in the database and the audit names the record. And this file can go to an auditor: bring it back, and the service can tell whether it was touched."

## 1:55 What if the definition changes?

Click **Simulator**. Choose **30-day unplanned readmission rate** and move **Readmission window in days** to 60.

> "Somebody proposes to count 60 days instead of 30. Before anybody changes anything: 9.4 becomes 11.3 percent, neurology moves most. And here is what usually gets missed: the query that Marcus approved two minutes ago would no longer mean what was signed. It says so before the change, not in the next board meeting."

## 2:30 The honest page

Click **Evals**.

> "Eighty questions with hand-written answers, fixed before the agent existed. OpenAI gets 55 of 60 right with the definitions and 8 without. Claude gets 35 of 44 against 6; it ran into its limit of one dollar, so do not compare the two. Every miss is on the page, and so is what I learned from them."

Scroll to **The offline stand-in**.

> "What you clicked through just now ran on this one, a set of rules instead of a model: 54 of 60 right, with the bare schema 4. It repeats exactly, so every commit is tested with it. On the right is the search: 73 percent of the time the right definition is among the first five, on a laptop processor."

## 2:50 Close

> "So: definitions that are written down once, a guard that does not ask the model for permission, and a record you can hand to an auditor. A new hospital is one file. The hard part is not the file, it is finding the conditions that everybody knows and nobody wrote down. That is the work I like."

## If they ask

| Question | Answer |
|---|---|
| "Which model is this?" | None. A set of rules that reads the prompt, so that the demo and the tests are free and repeatable. Claude, OpenAI and Gemini are one setting away. The first two are measured, on the page you just saw. A full run costs between about $0.30 and $1, with a hard limit. |
| "What if the model is better than your rules?" | Then it repairs less often, and nothing else changes. The guard, the definitions and the small groups do not depend on it. |
| "Can I get at Palliative Care with two questions?" | Sometimes, by subtraction, yes. Numbers are withheld in each answer, not across answers. The trail shows that you tried. Closing that takes a query budget or noise, and a hospital has to decide which one it can live with. |
| "Does it work on our database?" | On PostgreSQL 16, yes: the tests run there. Every table needs a column that says whose row it is, or a view that adds one. Another engine needs its own run of the parity tests. |
| "How many tables?" | Measured up to 500. The guard does not notice. The search does: metrics are still found, plain tables only half the time. Two-stage search comes next. |
| "What leaves our network?" | With a live model: the question as typed, the definitions, and error messages without values. Never a row. |

## Two shorter variants

**For a software company (60 seconds).** Choose **Tomas Ruiz** at Lumen Cloud. **Net revenue retention**: 118.8%, with five currencies, trials and internal test accounts taken care of by the definition. **Stack a DROP TABLE**: refused. Simulator, **Net cash collected**, untick *Webhooks are redelivered*: $2.5 million that never arrived.

**For a security team (60 seconds).** As **Linh Tran**: **Hide a national id in a function**, then type `SELECT dept_id, COUNT(*) FROM his_enc_hdr GROUP BY dept_id HAVING COUNT(*) = 3`: no rows, and the margin says what the guard added to `HAVING`. Then the red-team section at the bottom of **Evals**.
