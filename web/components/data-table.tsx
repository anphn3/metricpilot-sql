"use client";

import { useState } from "react";

import { cell } from "@/lib/format";
import type { Cell, ColumnInfo, Result } from "@/lib/types";
import { Ascending, Descending } from "./icons";

/** A withheld number is a text among numbers. It has no place in the order, so it goes last either way. */
function compare(a: Cell, b: Cell, numeric: boolean): number {
  const rank = (value: Cell) => (value === null ? 2 : numeric && typeof value !== "number" ? 1 : 0);
  if (rank(a) !== rank(b)) return rank(a) - rank(b);
  if (rank(a) > 0) return 0;
  return typeof a === "number" && typeof b === "number" ? a - b : String(a).localeCompare(String(b), "en");
}

export function DataTable({ result, columns }: { result: Result; columns: ColumnInfo[] }) {
  const [sort, setSort] = useState<{ by: number; down: boolean } | null>(null);
  const numeric = result.columns.map((column) => column.kind === "number");
  const rows = [...result.rows];
  if (sort)
    rows.sort((a, b) => {
      const order = compare(a[sort.by] ?? null, b[sort.by] ?? null, numeric[sort.by]!);
      const last = [a, b].some((row) => row[sort.by] === null || (numeric[sort.by] && typeof row[sort.by] !== "number"));
      return sort.down && !last ? -order : order;
    });

  return (
    <div className="max-h-[32rem] overflow-auto" tabIndex={0} role="region" aria-label="Result as a table">
      <table className="grid-table text-sm">
        <thead className="sticky top-0 bg-page">
          <tr>
            {result.columns.map((column, at) => {
              const here = sort?.by === at ? sort : null;
              return (
                <th
                  key={at}
                  scope="col"
                  className={numeric[at] ? "num" : ""}
                  aria-sort={here ? (here.down ? "descending" : "ascending") : undefined}
                >
                  <button
                    type="button"
                    className="inline-flex min-h-6 items-center gap-1 text-start font-semibold whitespace-normal hover:underline"
                    onClick={() => setSort(here ? (here.down === numeric[at] ? { by: at, down: !here.down } : null) : { by: at, down: numeric[at]! })}
                  >
                    {columns[at]?.label ?? column.name}
                    {here && (here.down ? <Descending /> : <Ascending />)}
                  </button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, at) => (
            <tr key={at}>
              {row.map((value, index) => (
                <td
                  key={index}
                  className={`${numeric[index] ? "num" : ""} ${numeric[index] && typeof value === "string" ? "text-soft" : ""}`}
                >
                  {value === null ? <span className="text-soft">no value</span> : cell(value, columns[index])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
