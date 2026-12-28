"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { ApiError, call } from "@/lib/api";
import { cell, change, duration, list, number, plural } from "@/lib/format";
import { annotate } from "@/lib/notes";
import { read, toWhatIf, write, type Draft } from "@/lib/what-if";
import type { Catalog, Effect, Metric, MetricImpact, QueryImpact, RowChange, Simulation, WhatIf } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { Line, Moves } from "./charts";
import { Choice } from "./choice";
import { Barred, Check, Marked, Warning } from "./icons";
import { useNames, useSession } from "./session";
import { DiffView, SqlView, Ticked } from "./sql-view";
import { Empty, Failure, Loading } from "./states";

export function Simulator() {
  const { me } = useSession();
  const catalog = useApi<Catalog>("/api/v1/semantic/catalog");
  if (!me.permissions.includes("run_simulator"))
    return (
      <Empty>
        A simulation runs new definitions on the warehouse, and {me.display_name} ({me.role_label.toLowerCase()}) may not do that. The analyst and the
        finance lead may.
      </Empty>
    );
  if (catalog.error) return <Failure what="The definitions did not load" error={catalog.error} retry={catalog.reload} />;
  if (!catalog.data) return <Loading what="the definitions" />;
  if (catalog.data.metrics.length === 0) return <Empty>Your role reads no metric that could be changed.</Empty>;
  return <Workbench catalog={catalog.data} />;
}

/** The last answer about the same thing stays while the next one is computed, so the page does not jump at every step of a slider. */
function useSimulation(what: WhatIf | null, about: string) {
  const { token } = useSession();
  const [found, setFound] = useState<{ key: string; about: string; data: Simulation | null; error: ApiError | null } | null>(null);
  const key = what && JSON.stringify(what);
  useEffect(() => {
    if (!key) return;
    const leaving = new AbortController();
    const timer = setTimeout(() => {
      call<Simulation>(token, "/api/v1/simulator/metric-impact", { method: "POST", body: JSON.parse(key), signal: leaving.signal }).then(
        (data) => setFound({ key, about, data, error: null }),
        (reason: unknown) => {
          if (leaving.signal.aborted) return;
          const error = reason instanceof ApiError ? reason : new ApiError(0, "unknown", String(reason));
          setFound({ key, about, data: null, error });
        },
      );
    }, 250);
    return () => {
      clearTimeout(timer);
      leaving.abort();
    };
  }, [token, key, about]);
  const mine = found?.about === about ? found : null;
  return key ? { data: mine?.data ?? null, error: mine?.key === key ? mine.error : null, loading: mine?.key !== key } : null;
}

function Workbench({ catalog }: { catalog: Catalog }) {
  const params = useSearchParams();
  const [draft, setDraft] = useState<Draft>(() => read(params, catalog));
  const metric = catalog.metrics.find((item) => item.name === draft.metric)!;
  const what = useMemo(() => toWhatIf(draft, metric), [draft, metric]);
  const found = useSimulation(what, draft.mode === "column" ? "a column" : metric.name);

  // the address always says what is on the page, so a simulation can be sent to somebody
  const address = write(draft, metric, catalog);
  useEffect(() => {
    const timer = setTimeout(() => window.history.replaceState(null, "", `/simulator${address && `?${address}`}`), 250);
    return () => clearTimeout(timer);
  }, [address]);

  return (
    <div className="grid gap-x-10 gap-y-8 lg:grid-cols-[19rem_minmax(0,1fr)] xl:grid-cols-[23rem_minmax(0,1fr)]">
      <Controls catalog={catalog} metric={metric} draft={draft} onChange={setDraft} />
      <section aria-label="What it would change" aria-busy={found?.loading} className={found?.loading && found.data ? "opacity-60 transition-opacity" : ""}>
        {found?.error ? (
          <Failure what="This change was not simulated" error={found.error} />
        ) : found?.data ? (
          <Outcome found={found.data} draft={draft} />
        ) : draft.mode === "metric" ? (
          <Definition of={metric} running={found !== null} />
        ) : found ? (
          <Loading what="the simulation" />
        ) : (
          <Empty>Choose a column to see which metrics and approved queries would stop working if the next release of the source system dropped it.</Empty>
        )}
      </section>
    </div>
  );
}

// -- what is changed --------------------------------------------------------------------------------------------------------

function Controls({ catalog, metric, draft, onChange }: { catalog: Catalog; metric: Metric; draft: Draft; onChange: (draft: Draft) => void }) {
  const set = (part: Partial<Draft>) => onChange({ ...draft, ...part });
  const other = (name: string): Partial<Draft> => ({ ...read(new URLSearchParams({ metric: name }), catalog), mode: "metric" });
  return (
    <form className="grid content-start gap-5" onSubmit={(event) => event.preventDefault()}>
      <h1 className="text-xl">What if</h1>
      <Choice
        label="What changes"
        options={[
          ["metric", "a definition changes"],
          ["column", "a column goes"],
        ]}
        value={draft.mode}
        onChange={(mode) => set({ mode })}
      />
      {draft.mode === "column" ? (
        <label className="grid gap-1">
          <span className="font-semibold">Column</span>
          <select className="field" value={draft.column} onChange={(event) => set({ column: event.target.value })}>
            <option value="">Choose a column</option>
            {catalog.tables.map((table) => (
              <optgroup key={table.name} label={`${table.label} (${table.name})`}>
                {table.columns
                  .filter((column) => column.readable)
                  .map((column) => (
                    <option key={column.name}>{`${table.name}.${column.name}`}</option>
                  ))}
              </optgroup>
            ))}
          </select>
        </label>
      ) : (
        <>
          <label className="grid gap-1">
            <span className="font-semibold">Metric</span>
            <select className="field" value={metric.name} onChange={(event) => set(other(event.target.value))}>
              {catalog.metrics.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          {Object.entries(metric.parameters).map(([name, parameter]) => (
            <Setting
              key={metric.name + name}
              {...parameter}
              value={draft.parameters[name] ?? parameter.default}
              onChange={(value) => set({ parameters: { ...draft.parameters, [name]: value } })}
            />
          ))}
          <fieldset>
            <legend className="font-semibold">Conditions that count</legend>
            <ul className="mt-1">
              {metric.filters.map((rule) => (
                <li key={rule.id}>
                  <label className="grid grid-cols-[1rem_minmax(0,1fr)] gap-2.5 py-1.5">
                    <input
                      type="checkbox"
                      className="mt-0.5 size-4"
                      checked={!draft.without.includes(rule.id)}
                      onChange={(event) =>
                        set({ without: event.target.checked ? draft.without.filter((id) => id !== rule.id) : [...draft.without, rule.id] })
                      }
                    />
                    <span>
                      {rule.reason}
                      <code className="block font-mono text-xs wrap-anywhere text-soft">
                        {rule.sql}
                      </code>
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </fieldset>
          <label className="grid gap-1">
            <span className="font-semibold">Compare by</span>
            <select className="field" value={draft.by} onChange={(event) => set({ by: event.target.value })}>
              <option value="">Only the total</option>
              {metric.dimensions.map((dimension) => (
                <option key={dimension.name} value={dimension.name}>
                  {dimension.label}
                </option>
              ))}
              {metric.over_time && <option value="month">Month</option>}
            </select>
          </label>
        </>
      )}
    </form>
  );
}

function Setting(of: { label: string; default: number; minimum: number; maximum: number; value: number; onChange: (value: number) => void }) {
  const [text, setText] = useState(String(of.value));
  const typed = Number(text);
  const valid = text !== "" && Number.isInteger(typed) && typed >= of.minimum && typed <= of.maximum;
  const change = (next: string) => {
    setText(next);
    const value = Number(next);
    if (next !== "" && Number.isInteger(value) && value >= of.minimum && value <= of.maximum) of.onChange(value);
  };
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_5rem] items-center gap-x-3 gap-y-1">
      <label className="col-span-2 font-semibold" htmlFor={of.label}>
        {of.label}
      </label>
      <input
        type="range"
        aria-label={`${of.label}, slider`}
        className="h-6 w-full"
        min={of.minimum}
        max={of.maximum}
        value={of.value}
        onChange={(event) => change(event.target.value)}
      />
      <input
        id={of.label}
        type="number"
        className="field tabular-nums"
        min={of.minimum}
        max={of.maximum}
        value={text}
        aria-invalid={!valid}
        onChange={(event) => change(event.target.value)}
      />
      <p className={`col-span-2 text-sm ${valid ? "text-soft" : "text-bad"}`} role={valid ? undefined : "alert"}>
        {valid ? `${of.default} today` : "A whole number"}, {of.minimum} to {of.maximum}
      </p>
    </div>
  );
}

function Definition({ of, running }: { of: Metric; running: boolean }) {
  const { me } = useSession();
  const annotated = useMemo(() => annotate(of.sql, { organization: me.tenant_name, rules: of.filters }), [of, me.tenant_name]);
  return (
    <div className="grid gap-5">
      <header className="max-w-prose">
        <h2 className="text-xl">{of.label}</h2>
        <p className="mt-1" aria-live="polite">
          {running
            ? "This definition and the changed one are running on the warehouse."
            : "This is the definition as it is. Move a setting or untick a condition, and both versions run on the warehouse. Nothing is saved."}
        </p>
      </header>
      <SqlView of={annotated} label={`SQL of ${of.label}`} />
    </div>
  );
}

// -- what it would change -----------------------------------------------------------------------------------------------------

const EFFECT: Record<string, { word: string; tone: string; icon: React.ReactNode }> = {
  breaks: { word: "Breaks", tone: "text-bad", icon: <Barred /> },
  drifts: { word: "Drifts", tone: "text-warn", icon: <Warning /> },
  review: { word: "Needs a look", tone: "text-warn", icon: <Warning /> },
  unaffected: { word: "Stays right", tone: "", icon: <Check /> },
};

function EffectWord({ effect }: { effect: Effect }) {
  const { word, tone, icon } = EFFECT[effect] ?? { word: effect, tone: "", icon: null };
  return (
    <Marked icon={icon} tone={tone}>
      {word}
    </Marked>
  );
}

function Outcome({ found, draft }: { found: Simulation; draft: Draft }) {
  const [metric] = found.metrics;
  const single = draft.mode === "metric" && metric;
  return (
    <div className="grid gap-8">
      {single ? <Numbers of={metric} what={found.change} /> : <Broken found={found} column={draft.column} />}
      <div className={`grid gap-x-10 gap-y-8 ${single ? "xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]" : ""}`}>
        {single && <Diff title="The definition" of={metric.diff} />}
        <Queries found={found} />
      </div>
      <p className="border-t border-line pt-3 text-soft">
        Both versions ran on the warehouse in {duration(found.elapsed_ms)}. Nothing was saved.{" "}
        {found.unaffected_metrics > 0 && `Not touched: ${plural(found.unaffected_metrics, "other metric")}.`}
      </p>
    </div>
  );
}

function Numbers({ of, what }: { of: MetricImpact; what: string[] }) {
  const { before, after, unit } = of;
  const numbers = typeof before === "number" && typeof after === "number";
  return (
    <article className="grid gap-6">
      <header>
        <h2 className="text-xl">{of.label}</h2>
        <p className="mt-1">
          <Ticked text={list(what)} />
        </p>
      </header>
      {numbers ? (
        <dl className="flex flex-wrap gap-x-12 gap-y-4">
          <Figure name="As defined now" value={number(before, unit)} quiet />
          <Figure name="With the change" value={number(after, unit)} />
          <Figure name={direction(of)} value={change(after - before, unit)} small />
        </dl>
      ) : (
        <p>
          <EffectWord effect={of.effect} />
          <span className="mt-1 block">{of.message}</span>
        </p>
      )}
      {of.rows.length > 0 && <Groups of={of} />}
    </article>
  );
}

function direction({ change: moved, better }: MetricImpact): string {
  if (!moved || better === "neutral") return "Difference";
  return (moved > 0) === (better === "up") ? "Looks better by" : "Looks worse by";
}

function Figure({ name, value, quiet, small }: { name: string; value: string; quiet?: boolean; small?: boolean }) {
  return (
    <div className="flex flex-col-reverse justify-end">
      <dt className="text-soft">{name}</dt>
      <dd className={`font-semibold tracking-tight ${small ? "flex h-13 items-end pb-1 text-2xl" : "text-figure"} ${quiet ? "text-soft" : ""}`}>{value}</dd>
    </div>
  );
}

function Groups({ of }: { of: MetricImpact }) {
  const { rows, unit, columns } = of;
  const name = (row: RowChange) => row.group.map((value, at) => cell(value, columns[at]) || "no value").join(", ");
  const value = (one: unknown) => (typeof one === "number" ? one : null);
  const by = columns[0]?.label.toLowerCase() ?? "group";
  if (of.by === "month") {
    const inOrder = [...rows].sort((a, b) => String(a.group[0]).localeCompare(String(b.group[0])));
    return (
      <Line
        marks={inOrder.map((row) => ({
          name: name(row),
          value: value(row.after),
          shown: number(row.after, unit),
          also: `${number(row.before, unit)} as defined now`,
        }))}
        context={[inOrder.map((row) => value(row.before))]}
        contextStroke="var(--rest)"
        unit={unit}
        label={`${of.label} by month with the change, and as defined now in gray`}
        height={260}
      />
    );
  }
  return (
    <Moves
      pairs={rows.map((row) => ({
        name: name(row),
        before: value(row.before),
        after: value(row.after),
        shown: row.change === null ? "withheld" : change(row.change, unit),
      }))}
      unit={unit}
      label={`${of.label} by ${by}, before and after`}
    />
  );
}

function Broken({ found, column }: { found: Simulation; column: string }) {
  const broken = found.metrics.filter((metric) => metric.effect === "breaks").length;
  return (
    <article className="grid gap-4">
      <h2 className="text-xl">
        Without <code className="font-mono text-lg">{column}</code>,{" "}
        {broken > 0
          ? `${plural(broken, "metric")} ${broken === 1 ? "breaks" : "break"}`
          : found.metrics.length > 0
            ? "every metric still runs, but not all of them mean the same"
            : "every metric stays as it is"}
      </h2>
      {found.metrics.length > 0 && (
        <ul className="border-t border-line">
          {found.metrics.map((metric) => (
            <li key={metric.name} className="border-b border-line">
              <details>
                <summary className="grid items-baseline gap-x-6 sm:grid-cols-[7rem_minmax(0,1fr)_minmax(0,1fr)]">
                  <EffectWord effect={metric.effect} />
                  <span className="font-semibold">{metric.label}</span>
                  <span className="text-soft">{metric.message}</span>
                </summary>
                <div className="ps-5 pb-5">
                  <DiffView lines={metric.diff} label={`Lines of ${metric.label} that use the column`} />
                </div>
              </details>
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

function Diff({ title, of }: { title: string; of: MetricImpact["diff"] }) {
  return (
    <section className="min-w-0">
      <h3 className="mb-2">{title}</h3>
      <DiffView lines={of} label={title} />
    </section>
  );
}

function Queries({ found }: { found: Simulation }) {
  const { verified_queries: queries, hidden_queries: hidden } = found;
  return (
    <section className="min-w-0">
      <h3 className="mb-2">Approved queries</h3>
      {queries.length === 0 ? (
        <p className="text-soft">None of them depends on this.</p>
      ) : (
        <ul className="border-t border-line">
          {queries.map((query) => (
            <li key={query.id} className="border-b border-line">
              <Affected query={query} />
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && <p className="mt-2 text-soft">Closed to your role: {plural(hidden, "more approved query", "more approved queries")}.</p>}
    </section>
  );
}

function Affected({ query }: { query: QueryImpact }) {
  const name = useNames();
  return (
    <details>
      <summary className="grid grid-cols-[7rem_minmax(0,1fr)] items-baseline gap-x-4">
        <EffectWord effect={query.effect} />
        <span>
          <span className="block font-semibold">{query.question}</span>
          <span className="block text-soft">
            {query.message}
            {query.changed_rows > 0 && ` ${query.changed_rows} of ${plural(query.total_rows, "row")} change.`}
          </span>
        </span>
      </summary>
      <div className="grid gap-3 ps-5 pb-5">
        <p className="text-soft">
          Approved by {name(query.approved_by)}.{query.needs_approval && " It would need a new approval."}{" "}
          <Link href={`/catalog?view=queries#${query.id}`} className="link">
            Open it in the catalog
          </Link>
        </p>
        {query.diff.length > 0 && <DiffView lines={query.diff} label="Approved SQL, before and after" />}
      </div>
    </details>
  );
}
