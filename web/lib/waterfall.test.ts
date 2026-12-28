import assert from "node:assert/strict";
import { test } from "node:test";

import type { Step } from "./types.ts";
import { bars, repairs } from "./waterfall.ts";

const step = (seq: number, state: string, detail: Record<string, unknown> | null, offset_ms = 0, latency_ms = 0) =>
  ({ seq, state, detail, offset_ms, latency_ms }) as unknown as Step;

test("a repair shows the query before it, the error and the query after it", () => {
  const steps = [
    step(1, "PLAN_SQL", { sql: "A" }),
    step(2, "SELF_HEAL", { sql: "A", problems: ["no such column"] }),
    step(3, "PLAN_SQL", { sql: "B" }),
    step(4, "SELF_HEAL", { sql: "B", problems: ["still wrong"] }),
    step(5, "PLAN_SQL", { sql: "", cannot_answer: "gives up" }),
  ];
  assert.deepEqual(repairs(steps), [
    { at: 2, before: "A", problems: ["no such column"], after: "B" },
    { at: 4, before: "B", problems: ["still wrong"], after: null },
  ]);
});

test("a hidden repair is not shown as an empty one", () => {
  assert.deepEqual(repairs([step(1, "SELF_HEAL", null)]), []);
});

test("bars stay inside the axis even if a clock was rounded", () => {
  const { bars: found, end } = bars([step(1, "PLAN_SQL", null, 0, 40), step(2, "EXECUTE", null, 40, 61)], 100);
  assert.equal(end, 101);
  for (const bar of found) assert.ok(bar.start + bar.size <= 1 + 1e-9);
});
