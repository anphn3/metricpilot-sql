import assert from "node:assert/strict";
import { test } from "node:test";

import { annotate, rulesOf } from "./notes.ts";
import type { Rewrite, Verdict } from "./types.ts";

const scan = (table: string): Rewrite => ({
  kind: "tenant_filter",
  message: `tenant_id = 'north' on every scan of ${table}`,
  table,
  columns: ["tenant_id"],
});
const limit = (message: string): Rewrite => ({ kind: "row_limit", message, table: null, columns: [] });

// As the service prints it: patients by diagnosis, with two counters for the privacy check.
const GOVERNED = `SELECT
  d.icd10_desc AS diagnosis,
  COUNT(DISTINCT p.pat_id) AS patients,
  NULLIF(COUNT(DISTINCT p.pat_id), 0) AS mp_k0,
  LEAST(
    NULLIF(COUNT(DISTINCT p.pat_id), 0),
    1
  ) AS mp_k1
FROM (
  SELECT
    enc_id,
    icd10_desc
  FROM his_diag_icd
  WHERE
    tenant_id = 'north' AND is_sens_dx = 0
) AS d
JOIN (
  SELECT
    pat_id,
    is_test_pat
  FROM his_pat_mstr
  WHERE
    tenant_id = 'north'
) AS p
  ON d.pat_id = p.pat_id
WHERE
  NOT d.enc_sts IN ('CNCL', 'NOSH') AND p.is_test_pat = 0
GROUP BY
  d.icd10_desc
LIMIT 500`;

test("every line the guard wrote is marked and explained once", () => {
  const { lines, notes } = annotate(GOVERNED, {
    organization: "North Hospital",
    rewrites: [
      { kind: "k_anonymity", message: "Numbers about fewer than 5 patients are withheld", table: null, columns: [] },
      scan("his_diag_icd"),
      { kind: "row_policy", message: "HIV diagnoses need a stated purpose", table: "his_diag_icd", columns: [] },
      scan("his_pat_mstr"),
      limit("LIMIT 500 instead of 10000"),
    ],
    privacy: { threshold: 5, label: "patients", hidden: ["mp_k0", "mp_k1"], floors: 0 },
  });
  assert.deepEqual(
    lines.flatMap((line, at) => (line.mark === "guard" ? [at + 1] : [])),
    [4, 5, 6, 7, 8, 15, 23, 30],
  );
  assert.deepEqual(
    notes.map((note) => [note.lines, note.texts]),
    [
      [[4, 5], ["Counts the patients behind each number. Fewer than 5, and the number is withheld."]],
      [[15, 23], ["Only rows of North Hospital. The same on both tables it reads."]],
      [[15], ["HIV diagnoses need a stated purpose."]],
      [[30], ["At most 500 rows leave the database. The query asked for 10,000."]],
    ],
  );
});

test("a condition that the guard added against small groups is explained, alone or behind the query's own", () => {
  const privacy = { threshold: 5, label: "patients", hidden: [], floors: 1 };
  const having = (condition: string) =>
    annotate(`SELECT\n  e.dept_id\nFROM his_enc_hdr AS e\nGROUP BY\n  e.dept_id\nHAVING\n${condition}\nLIMIT 500`, { organization: "", privacy });

  const shared = having("  COUNT(*) = 3 AND COALESCE(NULLIF(COUNT(DISTINCT e.pat_id), 0), 5) >= 5");
  assert.deepEqual(shared.notes, [
    {
      kind: "guard",
      lines: [7],
      texts: ["From `COALESCE` on: only groups of at least 5 patients. Otherwise a query could search for smaller ones."],
    },
  ]);
  const alone = having("  COALESCE(\n    LEAST(NULLIF(COUNT(DISTINCT e.pat_id), 0), NULLIF(COUNT(DISTINCT p.pat_id), 0)),\n    5\n  ) >= 5");
  assert.deepEqual(
    alone.lines.flatMap((line, at) => (line.mark === "guard" ? [at + 1] : [])),
    [7, 8, 9, 10],
  );
  assert.deepEqual(alone.notes[0]!.texts, ["Only groups of at least 5 patients. Otherwise a query could search for smaller ones."]);
  assert.deepEqual(having("  COUNT(*) >= 5").notes, []);
});

test("a condition is found under any alias and in either way of writing NOT IN", () => {
  const { notes, unplaced } = annotate(GOVERNED, {
    organization: "",
    rules: [
      { id: "a", sql: "enc_sts NOT IN ('CNCL', 'NOSH')", reason: "Cancelled visits did not happen" },
      { id: "b", sql: "x.is_test_pat = 0", reason: "Test patients are not patients" },
      { id: "c", sql: "e.enc_typ = 'IP'", reason: "Inpatients only" },
    ],
  });
  assert.deepEqual(notes, [
    { kind: "rule", lines: [27], texts: ["Cancelled visits did not happen.", "Test patients are not patients."] },
  ]);
  assert.deepEqual(unplaced, ["Inpatients only."]);
});

test("the alias of the definition wins over a look-alike on another table", () => {
  const sql = "WHERE\n  s.is_del = 0\n  AND a.is_del = 0\n  AND l.gap_days <= 30";
  const { notes, unplaced } = annotate(sql, {
    organization: "",
    rules: [
      { id: "a", sql: "a.is_del = 0", reason: "Deleted accounts" },
      { id: "s", sql: "s.is_del = 0", reason: "Deleted subscriptions" },
      { id: "g", sql: "l.gap_days <= 3", reason: "Another window" },
    ],
  });
  assert.deepEqual(
    notes.map((note) => [note.lines, note.texts]),
    [
      [[2], ["Deleted subscriptions."]],
      [[3], ["Deleted accounts."]],
    ],
  );
  assert.deepEqual(unplaced, ["Another window."]);
});

test("a placeholder in a definition stands for the value in the query", () => {
  const sql = "WHERE\n  e.dsch_ts < CAST('2026-11-30' AS DATE) - 30 * INTERVAL '1 DAY'\n  AND e.dsch_ts > e.adm_ts";
  const rule = { id: "f", sql: "e.dsch_ts < :as_of - :lookback_days * INTERVAL '1 day'", reason: "Still open" };
  assert.deepEqual(annotate(sql, { organization: "", rules: [rule] }).notes, [{ kind: "rule", lines: [2], texts: ["Still open."] }]);
});

test("a refusal points at the word it is about", () => {
  const sql = "SELECT\n  pat_id,\n  COALESCE(national_id_ssn, '') AS ref\nFROM his_pat_mstr";
  const refusal = { code: "restricted_column", severity: "security" as const, message: "It is restricted." };
  const found = annotate(sql, { organization: "", refusals: [{ ...refusal, subject: "his_pat_mstr.national_id_ssn" }] });
  assert.deepEqual(found.notes, [{ kind: "refusal", lines: [3], texts: ["It is restricted.", "On record as `restricted_column`."] }]);
  const general = annotate(sql, { organization: "", refusals: [{ ...refusal, subject: null }], said: refusal.message });
  assert.equal(general.lines[0]!.mark, "refusal");
  assert.deepEqual(general.notes[0]!.texts, ["On record as `restricted_column`."]);
});

test("a rule of the metric is not repeated for its table, and a rule that was not applied is not claimed", () => {
  const use = (id: string, state: "applied" | "missing") => ({ id, sql: id, reason: id, state, table: null });
  const verdict = {
    metrics: [{ name: "m", label: "M", filters: [use("one", "applied"), use("two", "missing")] }],
    table_filters: [use("one", "applied"), use("three", "applied"), use("four", "missing")],
  } as unknown as Verdict;
  assert.deepEqual(
    rulesOf(verdict).map((rule) => rule.id),
    ["one", "three"],
  );
});
