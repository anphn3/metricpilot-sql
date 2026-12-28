import assert from "node:assert/strict";
import { test } from "node:test";

import { cell, change, compact, moment, number, period } from "./format.ts";

// The same cases as in tests/test_answers.py would give: a headline and a table must not disagree.
test("numbers read like the headline of the service", () => {
  assert.equal(number(18.587360594795538, "percent"), "18.6%");
  assert.equal(number(4.533, "days"), "4.53 days");
  assert.equal(number(12.04, "days"), "12.0 days");
  assert.equal(number(18216426.4, "usd"), "$18,216,426");
  assert.equal(number(1168.23, "usd"), "$1,168");
  assert.equal(number(12.5, "usd"), "$12.50");
  assert.equal(number(-0.004), "0.00");
  assert.equal(number(120, "minutes"), "120 min");
  assert.equal(number(null), "no value");
});

test("a difference between percentages is given in points", () => {
  assert.equal(change(1.8878, "percent"), "+1.89 points");
  assert.equal(change(-2520000, "usd"), "-$2,520,000");
  assert.equal(change(0, "days"), "no change");
});

test("an axis is short", () => {
  assert.deepEqual([compact(15_000_000, "usd"), compact(1_500_000), compact(7.5, "percent")], ["$15M", "1.5M", "7.5%"]);
});

test("periods and codes are read the way their column says", () => {
  assert.equal(period("2026-10-01", "quarter"), "Q4 2026");
  assert.equal(period("2026-10-31", "month_end"), "Oct 2026");
  assert.equal(period("2026-10-05", "day"), "5 Oct 2026");
  const tier = { name: "tier", label: "Tier", unit: null, grain: null, meanings: { STARTER: "Starter" } };
  assert.deepEqual([cell("STARTER", tier), cell("OTHER", tier), cell(null, tier)], ["Starter", "OTHER", ""]);
});

test("a time carries its year only when it is not this one", () => {
  const now = new Date(2026, 11, 28);
  assert.equal(moment(new Date(2026, 11, 28, 9, 5).toISOString(), now), "28 Dec, 09:05");
  assert.equal(moment(new Date(2025, 0, 2, 23, 59).toISOString(), now), "2 Jan 2025, 23:59");
});
