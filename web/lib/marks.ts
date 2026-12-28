import { cell } from "./format.ts";
import type { Answer, Cell, ColumnInfo, Result } from "./types.ts";

interface Drawn {
  name: string;
  value: number | null;
  shown: string;
  strong?: boolean;
}

interface Axes {
  x: number;
  y: number;
  series: number;
  info: (at: number) => ColumnInfo | undefined;
}

function axes(result: Result, answer: Answer): Axes {
  const at = (name: string | null) => (name === null ? -1 : result.columns.findIndex((column) => column.name === name));
  const { x, y, series } = answer.chart;
  return { x: at(x), y: at(y), series: at(series), info: (index) => answer.columns[index] };
}

/** A withheld number stays a word. It must never be drawn as a zero. */
function mark(name: string, value: Cell, info: ColumnInfo | undefined): Drawn {
  const shown = value === null ? "no value" : cell(value, info);
  return { name, value: typeof value === "number" ? value : null, shown };
}

/** The headline names the highest and the lowest, so these two stand out. */
function emphasize(marks: Drawn[]): Drawn[] {
  const values = marks.flatMap((one) => (one.value === null ? [] : [one.value]));
  const ends = values.length > 2 ? [Math.max(...values), Math.min(...values)] : values;
  return marks.map((one) => ({ ...one, strong: one.value !== null && ends.includes(one.value) }));
}

export function barMarks(result: Result, answer: Answer): Drawn[] {
  const { x, y, info } = axes(result, answer);
  const marks = result.rows.map((row) => mark(cell(row[x] ?? null, info(x)) || "no value", row[y] ?? null, info(y)));
  // age groups, grades and periods have an order of their own; names do not, so the largest comes first
  const ordered = result.columns[x]?.kind !== "text" || marks.every((one) => /^[<>]?\d/.test(one.name));
  if (!ordered) marks.sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity));
  return emphasize(marks);
}

export function lineMarks(result: Result, answer: Answer): Drawn[] {
  const { x, y, info } = axes(result, answer);
  return sorted(result.rows, x).map((row) => mark(cell(row[x] ?? null, info(x)), row[y] ?? null, info(y)));
}

export function lineSeries(result: Result, answer: Answer): { name: string; marks: Drawn[] }[] {
  const { x, y, series, info } = axes(result, answer);
  const periods = distinct(sorted(result.rows, x).map((row) => row[x] ?? null));
  return distinct(result.rows.map((row) => row[series] ?? null)).map((one) => ({
    name: cell(one, info(series)) || "no value",
    marks: periods.map((when) => {
      const row = result.rows.find((item) => item[x] === when && item[series] === one);
      return mark(cell(when, info(x)), row?.[y] ?? null, info(y));
    }),
  }));
}

export function pairs(result: Result, answer: Answer) {
  const { x, y, series, info } = axes(result, answer);
  const name = (value: Cell, at: number) => cell(value, info(at)) || "no value";
  const found = new Map(result.rows.map((row) => [`${name(row[x] ?? null, x)}/${name(row[series] ?? null, series)}`, row[y] ?? null]));
  const marks = emphasize([...found].map(([key, value]) => mark(key, value, info(y))));
  const byKey = new Map(marks.map((one) => [one.name, one]));
  return {
    rows: distinct(result.rows.map((row) => name(row[x] ?? null, x))),
    series: distinct(result.rows.map((row) => name(row[series] ?? null, series))),
    at: (row: string, one: string) => byKey.get(`${row}/${one}`) ?? null,
  };
}

function sorted(rows: Cell[][], by: number): Cell[][] {
  return [...rows].sort((a, b) => String(a[by]).localeCompare(String(b[by]), "en"));
}

function distinct<T>(values: T[]): T[] {
  return [...new Set(values)];
}
