import assert from "node:assert/strict";
import { test } from "node:test";

import type { Catalog, Metric } from "./types.ts";
import { read, toWhatIf, write } from "./what-if.ts";

const metric = (name: string, more: Partial<Metric> = {}) =>
  ({
    name,
    dimensions: [{ name: "department", label: "Department" }],
    over_time: true,
    parameters: {},
    filters: [{ id: "unplanned_only", sql: "", reason: "" }],
    ...more,
  }) as unknown as Metric;
const window = { label: "Window", default: 30, minimum: 1, maximum: 90 };
const catalog = {
  metrics: [metric("stay"), metric("readmission", { parameters: { days: window } })],
  tables: [{ name: "pat", columns: [{ name: "id", readable: true }, { name: "ssn", readable: false }] }],
} as unknown as Catalog;
const open = (address: string) => read(new URLSearchParams(address), catalog);

test("an address and the form say the same thing", () => {
  for (const address of ["metric=readmission&by=month&p.days=60&without=unplanned_only", "metric=stay&by=", "column=pat.id", "metric=stay"]) {
    const draft = open(address);
    const found = write(draft, catalog.metrics.find((item) => item.name === draft.metric)!, catalog);
    assert.deepEqual([...new URLSearchParams(found)].sort(), [...new URLSearchParams(address)].sort(), address);
  }
});

test("what the catalog does not know is not taken from an address", () => {
  assert.deepEqual(open("metric=none&by=salary&p.days=500&without=x"), {
    mode: "metric",
    metric: "stay",
    by: "department",
    parameters: {},
    without: [],
    column: "",
  });
  assert.deepEqual(open("metric=readmission&p.days=91").parameters, {});
  assert.equal(open("column=pat.ssn").column, "");
});

test("nothing is asked until something differs from today", () => {
  const [, readmission] = catalog.metrics as [Metric, Metric];
  assert.equal(toWhatIf(open("metric=readmission&p.days=30"), readmission), null);
  assert.equal(toWhatIf(open("column="), readmission), null);
  assert.deepEqual(toWhatIf(open("metric=readmission&p.days=60&by="), readmission), {
    metric: "readmission",
    parameters: { days: 60 },
    without_filters: [],
  });
});
