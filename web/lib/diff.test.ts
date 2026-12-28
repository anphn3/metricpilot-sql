import assert from "node:assert/strict";
import { test } from "node:test";

import { diffLines, hunks } from "./diff.ts";

test("a diff keeps the common lines and rebuilds both sides", () => {
  const before = "SELECT\n  a,\n  b\nFROM t\nGROUP BY\n  a";
  const after = "SELECT\n  a,\n  c\nFROM t\nWHERE x\nGROUP BY\n  a";
  const lines = diffLines(before, after);
  const side = (skip: string) => lines.filter((line) => line.op !== skip).map((line) => line.text).join("\n");
  assert.equal(side("added"), before);
  assert.equal(side("removed"), after);
  assert.deepEqual(
    lines.filter((line) => line.op !== "same").map((line) => [line.op, line.text]),
    [["removed", "  b"], ["added", "  c"], ["added", "WHERE x"]],
  );
});

test("unchanged stretches are left out and counted", () => {
  const many = Array.from({ length: 20 }, (_, at) => `line ${at + 1}`);
  const { parts, rest } = hunks(diffLines(many.join("\n"), many.with(9, "changed").join("\n")), 2);
  assert.equal(parts.length, 1);
  assert.deepEqual([parts[0]!.skipped, rest], [7, 8]);
  assert.deepEqual(
    parts[0]!.lines.map((line) => [line.op, line.before, line.after]),
    [["same", 8, 8], ["same", 9, 9], ["removed", 10, null], ["added", null, 10], ["same", 11, 11], ["same", 12, 12]],
  );
});
