"use client";

import { useState } from "react";

import { cell } from "@/lib/format";
import { barMarks, lineMarks, lineSeries, pairs } from "@/lib/marks";
import type { Answer, Result } from "@/lib/types";
import { BarPanels, Bars, Line, LinePanels } from "./charts";
import { Choice } from "./choice";
import { DataTable } from "./data-table";

/** One number is its own headline. */
export function Figure({ result, answer: { chart, columns } }: { result: Result; answer: Answer }) {
  const at = result.columns.findIndex((column) => column.name === chart.y);
  const x = result.columns.findIndex((column) => column.name === chart.x);
  const [row] = result.rows;
  return (
    <>
      <span className="block text-figure tracking-tight">{cell(row?.[at] ?? null, columns[at]) || "No value"}</span>
      <span className="text-base font-normal">
        {columns[at]?.label}
        {x >= 0 && `, ${cell(row?.[x] ?? null, columns[x])}`}
      </span>
    </>
  );
}

export function ResultView({ result, answer }: { result: Result; answer: Answer }) {
  const [view, setView] = useState<"chart" | "table">("chart");
  const { chart, columns } = answer;
  if (result.rows.length === 0) return <p className="text-soft">The query ran and found no rows.</p>;
  if (chart.kind === "table") return <DataTable result={result} columns={columns} />;

  if (chart.kind === "kpi_card") return null; // the figure is the headline

  const y = columns.find((column) => column.name === chart.y);
  const unit = y?.unit ?? null;
  const label = y?.label ?? "Result";
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3>{label}</h3>
        <Choice
          label="Show the result as"
          options={[
            ["chart", "Chart"],
            ["table", "Table"],
          ]}
          value={view}
          onChange={setView}
        />
      </div>
      {view === "table" ? (
        <DataTable result={result} columns={columns} />
      ) : chart.kind === "bar" ? (
        <Bars marks={barMarks(result, answer)} label={label} />
      ) : chart.kind === "grouped_bar" ? (
        <BarPanels {...pairs(result, answer)} unit={unit} label={label} />
      ) : chart.series ? (
        <LinePanels panels={lineSeries(result, answer)} unit={unit} />
      ) : (
        <Line marks={lineMarks(result, answer)} unit={unit} label={label} />
      )}
    </div>
  );
}
