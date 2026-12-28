import type { Catalog, Metric, WhatIf } from "./types.ts";

export interface Draft {
  mode: "metric" | "column";
  metric: string;
  by: string; // a dimension, "month", or "" for the total alone
  parameters: Record<string, number>;
  without: string[];
  column: string; // table.column
}

/** An address may come from anybody: what the catalog does not know is left out. */
export function read(params: { get(name: string): string | null; getAll(name: string): string[] }, catalog: Catalog): Draft {
  const metric = catalog.metrics.find((item) => item.name === params.get("metric")) ?? catalog.metrics[0]!;
  const parameters: Record<string, number> = {};
  for (const [name, { minimum, maximum }] of Object.entries(metric.parameters)) {
    const given = params.get(`p.${name}`);
    const value = Number(given);
    if (given && Number.isInteger(value) && value >= minimum && value <= maximum) parameters[name] = value;
  }
  const splits = [...metric.dimensions.map((dimension) => dimension.name), ...(metric.over_time ? ["month"] : []), ""];
  const by = params.get("by");
  const column = params.get("column") ?? "";
  const known = catalog.tables.some((table) => table.columns.some((one) => one.readable && `${table.name}.${one.name}` === column));
  return {
    mode: params.get("column") === null ? "metric" : "column",
    metric: metric.name,
    by: by !== null && splits.includes(by) ? by : splits[0]!,
    parameters,
    without: params.getAll("without").filter((id) => metric.filters.some((rule) => rule.id === id)),
    column: known ? column : "",
  };
}

export function write(draft: Draft, metric: Metric, catalog: Catalog): string {
  if (draft.mode === "column") return new URLSearchParams({ column: draft.column }).toString();
  const params = new URLSearchParams({ metric: metric.name });
  if (draft.by !== read(params, catalog).by) params.set("by", draft.by);
  for (const [name, value] of Object.entries(changed(draft, metric))) params.set(`p.${name}`, String(value));
  for (const id of draft.without) params.append("without", id);
  return params.toString();
}

/** What to ask the service, or nothing as long as nothing differs from today. */
export function toWhatIf(draft: Draft, metric: Metric): WhatIf | null {
  if (draft.mode === "column") return draft.column ? { without_column: draft.column } : null;
  const parameters = changed(draft, metric);
  if (Object.keys(parameters).length === 0 && draft.without.length === 0) return null;
  return { metric: metric.name, parameters, without_filters: [...draft.without].sort(), ...(draft.by ? { by: draft.by } : {}) };
}

function changed(draft: Draft, metric: Metric): Record<string, number> {
  return Object.fromEntries(Object.entries(draft.parameters).filter(([name, value]) => metric.parameters[name]?.default !== value));
}
