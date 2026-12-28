import assert from "node:assert/strict";
import { test } from "node:test";

import { barMarks, lineSeries, pairs } from "./marks.ts";
import type { Answer, Cell, ColumnInfo, Result } from "./types.ts";

const info = (name: string, more: Partial<ColumnInfo> = {}): ColumnInfo => ({
  name,
  label: name,
  unit: null,
  grain: null,
  meanings: {},
  ...more,
});

function shaped(kinds: Result["columns"], rows: Cell[][], columns: ColumnInfo[], series: string | null = null) {
  const chart = { kind: "bar", x: columns[0]!.name, y: columns.at(-1)!.name, series, reason: "" };
  return [{ columns: kinds, rows, truncated: false, suppression: null }, { columns, chart } as unknown as Answer] as const;
}

test("a withheld number is drawn as a word and comes last, never as a zero", () => {
  const marks = barMarks(
    ...shaped(
      [{ name: "dept", kind: "text" }, { name: "rate", kind: "number" }],
      [["Oncology", 18.6], ["Palliative Care", "<5 suppressed"], ["Surgery", 7.3], ["Cardiology", 14.7]],
      [info("dept"), info("rate", { unit: "percent" })],
    ),
  );
  assert.deepEqual(
    marks.map((mark) => [mark.name, mark.value, mark.shown, mark.strong]),
    [
      ["Oncology", 18.6, "18.6%", true],
      ["Cardiology", 14.7, "14.7%", false],
      ["Surgery", 7.3, "7.3%", true],
      ["Palliative Care", null, "<5 suppressed", false],
    ],
  );
});

test("groups with an order of their own keep it", () => {
  const rows: Cell[][] = [["0-17", 3], ["18-39", 9], ["40-64", 5]];
  const kinds: Result["columns"] = [{ name: "age", kind: "text" }, { name: "n", kind: "number" }];
  assert.deepEqual(barMarks(...shaped(kinds, rows, [info("age"), info("n")])).map((mark) => mark.name), ["0-17", "18-39", "40-64"]);
});

test("a period that one series lacks is a gap", () => {
  const kinds: Result["columns"] = [
    { name: "month", kind: "date" },
    { name: "tier", kind: "text" },
    { name: "arr", kind: "number" },
  ];
  const columns = [info("month", { grain: "month" }), info("tier", { meanings: { T: "Team" } }), info("arr", { unit: "usd" })];
  const rows: Cell[][] = [["2026-02-01", "T", 5], ["2026-01-01", "T", 4], ["2026-02-01", "S", 1]];
  const [result, answer] = shaped(kinds, rows, columns, "tier");
  assert.deepEqual(
    lineSeries(result, answer).map((one) => [one.name, one.marks.map((mark) => [mark.name, mark.value])]),
    [
      ["Team", [["Jan 2026", 4], ["Feb 2026", 5]]],
      ["S", [["Jan 2026", null], ["Feb 2026", 1]]],
    ],
  );
  const table = pairs(result, answer);
  assert.deepEqual([table.series, table.at("Jan 2026", "S")], [["Team", "S"], null]);
});
