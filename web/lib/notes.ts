import type { Rewrite, Rule, Verdict, Violation } from "./types.ts";

// guard: the sandbox wrote this line. rule: a definition asks for it. refusal: this is why the query did not run.
export type NoteKind = "guard" | "rule" | "refusal";

export interface Note {
  kind: NoteKind;
  lines: number[]; // where to look, counted from 1
  texts: string[];
}

export interface Annotated {
  lines: { text: string; mark: NoteKind | null }[];
  notes: Note[];
  unplaced: string[]; // rules that hold, but that no single line shows
}

export interface Sources {
  organization: string;
  rewrites?: Rewrite[];
  privacy?: Verdict["k_anonymity"];
  rules?: Rule[];
  refusals?: Violation[];
  said?: string; // the refusal that already stands above the SQL
}

/** The guard and the semantic layer say what they did, not in which line. The SQL always comes out of the same
 *  printer, so the lines can be found again. */
export function annotate(sql: string, from: Sources): Annotated {
  const text = sql.split("\n");
  const marks: (NoteKind | null)[] = text.map(() => null);
  const notes: Note[] = [];

  const add = (kind: NoteKind, ranges: [number, number][], ...texts: string[]) => {
    if (ranges.length === 0) return;
    for (const [first, last] of ranges) for (let at = first; at <= last; at++) marks[at] ??= kind;
    notes.push({ kind, lines: ranges.map(([first]) => first + 1), texts });
  };
  const holding = (test: (line: string, at: number) => boolean): [number, number][] =>
    text.flatMap((line, at) => (test(line, at) ? [[at, at] as [number, number]] : []));

  for (const refusal of from.refusals ?? []) {
    const at = offender(text, refusal);
    const message = refusal.message === from.said ? [] : [refusal.message];
    add("refusal", [[at, at]], ...message, `On record as \`${refusal.code}\`.`);
  }

  const rewrites = from.rewrites ?? [];
  const scans = rewrites.filter((item) => item.kind === "tenant_filter");
  const predicate = scans[0]?.message.split(" on every scan of ")[0];
  if (predicate) {
    const found = holding((line) => line.includes(predicate));
    const tables = found.length === 2 ? "both" : `all ${found.length}`;
    const every = found.length > 1 ? ` The same on ${tables} tables it reads.` : "";
    add("guard", found, `Only rows of ${from.organization}.${every}`);
  }
  for (const rewrite of rewrites) {
    if (rewrite.kind === "row_policy")
      add("guard", policyLines(text, rewrite.table ?? "", predicate ?? ""), sentence(rewrite.message));
    if (rewrite.kind === "wildcard")
      add("guard", [[0, 0]], `The star leaves out ${rewrite.columns.join(", ")}: not for this role.`);
    if (rewrite.kind === "clock") {
      const day = /\d{4}-\d\d-\d\d/.exec(rewrite.message)?.[0] ?? "";
      add("guard", holding((line) => line.includes(`'${day}'`)), sentence(rewrite.message));
    }
    if (rewrite.kind === "row_limit") {
      const [, limit, asked] = /LIMIT (\d+)(?: instead of (\d+))?/.exec(rewrite.message) ?? [];
      const last = text.findLastIndex((line) => /^LIMIT /.test(line));
      const rather = asked ? ` The query asked for ${Number(asked).toLocaleString("en-US")}.` : "";
      if (last >= 0) add("guard", [[last, last]], `At most ${limit} rows leave the database.${rather}`);
    }
  }
  if (from.privacy?.hidden.length) {
    const { label, threshold } = from.privacy;
    const counters = holding((line) => /\bAS mp_k\d*\b/.test(line)).map(([at]): [number, number] => [start(text, at), at]);
    add("guard", counters, `Counts the ${label} behind each number. Fewer than ${threshold}, and the number is withheld.`);
  }
  if (from.privacy?.floors) {
    const { label, threshold } = from.privacy;
    const floors = holding((line, at) => line.endsWith(`) >= ${threshold}`) && text[start(text, at)]!.includes("COALESCE("));
    const shared = floors.some(([at]) => !/^\s*(AND )?COALESCE\(/.test(text[start(text, at)]!));
    add(
      "guard",
      floors.map(([at]): [number, number] => [start(text, at), at]),
      `${shared ? "From `COALESCE` on: only" : "Only"} groups of at least ${threshold} ${label}. Otherwise a query could search for smaller ones.`,
    );
  }

  const unplaced: string[] = [];
  const byLine = new Map<string, Note>();
  for (const rule of from.rules ?? []) {
    const lines = find(text, marks, rule.sql);
    if (lines.length === 0) unplaced.push(sentence(rule.reason));
    else {
      const key = lines.join();
      const there = byLine.get(key);
      if (there) there.texts.push(sentence(rule.reason));
      else byLine.set(key, { kind: "rule", lines: lines.map((at) => at + 1), texts: [sentence(rule.reason)] });
    }
  }
  for (const note of byLine.values()) {
    for (const line of note.lines) marks[line - 1] ??= "rule";
    notes.push({ ...note, texts: [...new Set(note.texts)] });
  }

  notes.sort((a, b) => a.lines[0]! - b.lines[0]!);
  return { lines: text.map((line, at) => ({ text: line, mark: marks[at]! })), notes, unplaced: [...new Set(unplaced)] };
}

/** The conditions of a metric first, then those of its tables that the metric does not already state. */
export function rulesOf(verdict: Verdict): Rule[] {
  const metric = verdict.metrics.flatMap((item) => item.filters).filter((item) => item.state === "applied");
  const stated = new Set(metric.map((item) => item.id));
  const table = verdict.table_filters.filter((item) => item.state === "applied" && !stated.has(item.id));
  return [...metric, ...table];
}

/** As the definition writes it if possible, otherwise whatever the query called the table. */
function find(text: string[], marks: (NoteKind | null)[], sql: string): number[] {
  const exact = positions(text, marks, plain(sql), plain);
  return exact.length > 0 ? exact : positions(text, marks, bare(sql), bare);
}

function positions(text: string[], marks: (NoteKind | null)[], wanted: string, shape: (sql: string) => string): number[] {
  const there = pattern(wanted);
  return text.flatMap((line, at) => (marks[at] !== "guard" && there.test(shape(line)) ? [at] : []));
}

function plain(sql: string): string {
  return sql.replace(/\bNOT ([\w.]+) IN \(/g, "$1 NOT IN (").replace(/\s+/g, " ").trim();
}

function bare(sql: string): string {
  return plain(sql).replace(/\b[a-z_]\w*\.(?=[a-z_])/g, "");
}

/** `gap_days <= 3` is not in `gap_days <= 30`. A placeholder like `:lookback_days` stands for whatever was put there. */
function pattern(wanted: string): RegExp {
  const parts = wanted.split(/:[a-z_]\w*/).map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  return new RegExp(`(?<![\\w.])${parts.join(".{1,60}?")}(?!\\w)`, "i");
}

/** The first line of the select item that ends at `last`. */
function start(text: string[], last: number): number {
  const indent = (line: string) => line.length - line.trimStart().length;
  let at = last;
  if (text[last]!.trimStart().startsWith(")"))
    do at--;
    while (at > 0 && indent(text[at]!) > indent(text[last]!));
  return at;
}

/** Inside the scan of one table: the conditions that are there besides the organization's own. */
function policyLines(text: string[], table: string, predicate: string): [number, number][] {
  const found: [number, number][] = [];
  text.forEach((line, at) => {
    if (line.trim() !== `FROM ${table}` || text[at + 1]?.trim() !== "WHERE") return;
    for (let next = at + 2; next < text.length && !text[next]!.trimStart().startsWith(")"); next++)
      if (text[next]!.trim() !== predicate) found.push([next, next]);
  });
  return found;
}

function offender(text: string[], refusal: Violation): number {
  const subject = refusal.subject?.split(".").at(-1)?.toLowerCase();
  const at = subject ? text.findIndex((line) => line.toLowerCase().includes(subject)) : -1;
  return Math.max(at, 0);
}

function sentence(text: string): string {
  return /[.!?]$/.test(text) ? text : `${text}.`;
}
