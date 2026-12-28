import type { Cell, ColumnInfo, Grain, Unit } from "./types.ts";

const AFTER: Partial<Record<Unit, string>> = { percent: "%", days: " days", minutes: " min", months: " months" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Worded like the headline the service writes, so one number never reads two ways on a page. */
export function number(value: Cell, unit?: Unit | null): string {
  if (value === null) return "no value";
  if (typeof value !== "number") return String(value);
  const size = Math.abs(value);
  let digits: number;
  if (Number.isInteger(value) || size >= 1000) digits = 0;
  else if (unit === "usd") digits = 2;
  else digits = size >= 10 || unit === "percent" ? 1 : 2;
  const text = size.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const sign = value < 0 && /[1-9]/.test(text) ? "-" : "";
  return unit === "usd" ? `${sign}$${text}` : `${sign}${text}${(unit && AFTER[unit]) || ""}`;
}

/** For an axis: 1.2M instead of 1,200,000. */
export function compact(value: number, unit?: Unit | null): string {
  const size = Math.abs(value);
  const [by, letter] = size >= 1e9 ? [1e9, "B"] : size >= 1e6 ? [1e6, "M"] : size >= 1e4 ? [1e3, "K"] : [1, ""];
  const text = (size / by).toLocaleString("en-US", { maximumFractionDigits: by === 1 ? 2 : 1 });
  const sign = value < 0 ? "-" : "";
  if (unit === "usd") return `${sign}$${text}${letter}`;
  return `${sign}${text}${letter}${unit === "percent" ? "%" : ""}`;
}

/** The difference between two values of a metric. Between two percentages those are points, not percent. */
export function change(value: number, unit?: Unit | null): string {
  const size = Math.abs(value);
  const text = unit === "percent" ? `${size.toFixed(2)} points` : number(size, unit);
  if (!/[1-9]/.test(text)) return value === 0 ? "no change" : "too small to show";
  return `${value > 0 ? "+" : "-"}${text}`;
}

export function period(value: Cell, grain?: Grain | null): string {
  const found = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(value));
  if (!found) return value === null ? "no date" : String(value);
  const [year, month, day] = [Number(found[1]), Number(found[2]), Number(found[3])];
  const name = MONTHS[month - 1] ?? "";
  if (grain === "year") return String(year);
  if (grain === "quarter") return `Q${Math.floor((month + 2) / 3)} ${year}`;
  if (grain === "month" || grain === "month_end") return `${name} ${year}`;
  return `${day} ${name} ${year}`;
}

/** One cell of a result, the way its column says it should be read. */
export function cell(value: Cell, column?: ColumnInfo): string {
  if (value === null) return "";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") return number(value, column?.unit);
  if (column?.grain) return period(value, column.grain);
  return column?.meanings[value] ?? value;
}

export function duration(ms: number): string {
  if (ms < 1) return "<1 ms";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

/** What a model costs. One question is a fraction of a cent, so four digits, always, to keep a column readable. */
export function money(usd: number): string {
  return usd === 0 ? "$0" : `$${usd.toFixed(usd < 0.1 ? 4 : 2)}`;
}

export function percent(rate: number, digits = 1): string {
  return `${(rate * 100).toFixed(digits)}%`;
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}

/** 28 Dec, 09:14 in the reader's own time zone; the year only when it is another one. */
export function moment(iso: string, now = new Date()): string {
  const at = new Date(iso);
  const day = `${at.getDate()} ${MONTHS[at.getMonth()]}${at.getFullYear() === now.getFullYear() ? "" : ` ${at.getFullYear()}`}`;
  return `${day}, ${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
}

/** wildcard_restricted -> Wildcard restricted */
export function words(code: string): string {
  const text = code.replace(/[_:]/g, " ").trim().toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function list(items: string[]): string {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;
}
