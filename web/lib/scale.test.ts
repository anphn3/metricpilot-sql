import assert from "node:assert/strict";
import { test } from "node:test";

import { axis, spread } from "./scale.ts";

test("an axis has round steps and holds every value", () => {
  assert.deepEqual(axis([6.8, 11.9], { zero: false }), [0, 5, 10, 15]);
  assert.deepEqual(axis([15.1e6, 18.2e6], { zero: false }), [15e6, 16e6, 17e6, 18e6, 19e6]);
  assert.deepEqual(axis([-3, 8], { zero: true }), [-5, 0, 5, 10]);
  assert.deepEqual(axis([0, 0], { zero: true }), [0, 0.2, 0.4, 0.6, 0.8, 1]);
  assert.deepEqual(axis([2.2, 20.3], { zero: true }), [0, 5, 10, 15, 20, 25]);
  assert.deepEqual(axis([1.9e6], { zero: true, count: 2 }), [0, 1e6, 2e6]);
  for (const values of [[0.1, 0.3], [1, 1], [99.9, 100.1], [1e-6, 3e-6]]) {
    const ticks = axis(values, { zero: false });
    assert.ok(ticks[0]! <= Math.min(...values) && ticks.at(-1)! >= Math.max(...values), String(values));
  }
});

test("labels that would overlap are thinned out, the newest stays", () => {
  assert.deepEqual(spread(5, 500, 50), [0, 1, 2, 3, 4]);
  assert.deepEqual(spread(17, 500, 60), [1, 4, 7, 10, 13, 16]);
});
