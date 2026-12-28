import assert from "node:assert/strict";
import { test } from "node:test";

import { layout } from "./graph.ts";
import type { Join } from "./types.ts";

const join = (left: string, right: string): Join => ({ left, right, condition: "", cardinality: "many_to_one" });

test("facts stand left of what they look up, and nothing shares a place", () => {
  const joins = [join("sub", "acct"), join("sub", "plan"), join("inv", "sub"), join("inv", "acct"), join("pay", "acct")];
  const found = layout(["acct", "plan", "sub", "inv", "pay", "alone"], joins);
  assert.equal(found.layers, 3);
  for (const { left, right } of joins) assert.ok(found.at.get(left)!.layer < found.at.get(right)!.layer, `${left} ${right}`);
  assert.equal(new Set([...found.at.values()].map((stop) => `${stop.layer} ${stop.row}`)).size, 6);
  // inv -> acct crosses the middle layer in a row that no table stands in
  const crossing = found.edges.find((edge) => edge.join.left === "inv" && edge.join.right === "acct")!.via;
  assert.equal(crossing.length, 3);
  assert.ok(![...found.at.values()].some((stop) => stop.layer === 1 && stop.row === crossing[1]!.row));
});

test("tables that join in a circle still get a place", () => {
  const found = layout(["a", "b"], [join("a", "b"), join("b", "a")]);
  assert.equal(found.at.size, 2);
});
