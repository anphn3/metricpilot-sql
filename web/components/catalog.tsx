"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { call } from "@/lib/api";
import { list, moment, plural, words } from "@/lib/format";
import { annotate } from "@/lib/notes";
import type { Better, Catalog as Definitions, Metric, Table, Unit, VerifiedQuery } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { Facts } from "./facts";
import { Barred, Marked } from "./icons";
import { JoinGraph, keys } from "./join-graph";
import { useNames, useSession } from "./session";
import { CopyButton, SqlView } from "./sql-view";
import { Empty, Failure, Loading } from "./states";
import { Tabs } from "./tabs";

const UNIT: Record<Unit, string> = {
  usd: "US dollars",
  percent: "Percent",
  count: "A count",
  days: "Days",
  minutes: "Minutes",
  months: "Months",
};
const BETTER: Record<Better, string> = { up: ", higher is better", down: ", lower is better", neutral: "" };

export function Catalog() {
  const { me } = useSession();
  const params = useSearchParams();
  const catalog = useApi<Definitions>("/api/v1/semantic/catalog");
  const queries = useApi<{ verified_queries: VerifiedQuery[]; hidden: number }>("/api/v1/verified-queries?retired=true");
  const view = params.get("view") ?? "metrics";
  const { data } = catalog;

  return (
    <div className="grid gap-6">
      <header>
        <h1 className="text-xl">Catalog of {me.tenant_name}</h1>
        <Tabs
          label="Parts of the catalog"
          items={[
            { href: "/catalog", name: "Metrics", count: data?.metrics.length, here: view === "metrics" },
            { href: "/catalog?view=tables", name: "Tables", count: data?.tables.length, here: view === "tables" },
            { href: "/catalog?view=queries", name: "Approved queries", count: queries.data?.verified_queries.length, here: view === "queries" },
          ]}
        />
      </header>
      {view === "queries" ? (
        queries.data ? (
          <Queries {...queries.data} metrics={data?.metrics ?? []} reload={queries.reload} />
        ) : queries.error ? (
          <Failure what="The approved queries did not load" error={queries.error} retry={queries.reload} />
        ) : (
          <Loading what="the approved queries" />
        )
      ) : data ? (
        view === "tables" ? (
          <Tables catalog={data} name={params.get("table")} />
        ) : (
          <Metrics catalog={data} name={params.get("metric")} />
        )
      ) : catalog.error ? (
        <Failure what="The catalog did not load" error={catalog.error} retry={catalog.reload} />
      ) : (
        <Loading what="the catalog" />
      )}
    </div>
  );
}

// -- metrics ------------------------------------------------------------------------------------------------------------

function Metrics({ catalog, name }: { catalog: Definitions; name: string | null }) {
  const metric = catalog.metrics.find((item) => item.name === name) ?? (name === null ? catalog.metrics[0] : undefined);
  if (catalog.metrics.length === 0)
    return (
      <Empty>
        No metric rests only on tables that your role reads. Closed to it: {plural(catalog.closed_metrics, "metric")}.
      </Empty>
    );
  return (
    <div className="grid gap-x-10 gap-y-6 lg:grid-cols-[14rem_minmax(0,1fr)]">
      <nav aria-label="Metrics" className={name ? "max-lg:hidden" : ""}>
        <ul className="border-t border-line lg:sticky lg:top-18">
          {catalog.metrics.map((item) => (
            <li key={item.name} className="border-b border-line">
              <Link
                href={`/catalog?metric=${item.name}`}
                scroll={false}
                aria-current={item === metric ? "true" : undefined}
                className="block py-2 text-soft hover:text-ink aria-[current=true]:font-semibold aria-[current=true]:text-ink"
              >
                {item.label}
              </Link>
            </li>
          ))}
          {catalog.closed_metrics > 0 && (
            <li className="py-2 text-sm text-soft">Closed to your role: {plural(catalog.closed_metrics, "more metric")}.</li>
          )}
        </ul>
      </nav>
      <div className={name ? "" : "max-lg:hidden"}>
        <Link href="/catalog" scroll={false} className="link alone mb-4 lg:hidden">
          All metrics
        </Link>
        {metric ? (
          <Definition key={metric.name} metric={metric} catalog={catalog} />
        ) : (
          <Empty>There is no metric called {name} that your role can use.</Empty>
        )}
      </div>
    </div>
  );
}

function Definition({ metric, catalog }: { metric: Metric; catalog: Definitions }) {
  const { me } = useSession();
  const annotated = useMemo(() => annotate(metric.sql, { organization: me.tenant_name, rules: metric.filters }), [metric, me.tenant_name]);
  const splits = metric.dimensions.map((dimension) => dimension.label.toLowerCase());
  return (
    <article className="grid gap-x-10 gap-y-6 xl:grid-cols-[minmax(0,1fr)_17rem]">
      <div className="grid min-w-0 content-start gap-5">
        <header className="max-w-prose">
          <h2 className="text-xl">{metric.label}</h2>
          <p className="mt-1">{metric.description}</p>
        </header>
        <section className="grid min-w-0 gap-3">
          <div className="flex items-center justify-between gap-4">
            <h3>Its definition</h3>
            <CopyButton text={metric.sql} />
          </div>
          <SqlView of={annotated} label={`SQL of ${metric.label}`} />
          {annotated.unplaced.length > 0 && <p className="text-xs text-soft">Also part of it: {annotated.unplaced.join(" ")}</p>}
        </section>
      </div>
      <aside className="grid content-start gap-5">
        <Facts
          of={[
            ["Unit", UNIT[metric.unit] + BETTER[metric.better]],
            ["Splits by", list([...splits, ...(metric.over_time ? ["month"] : [])])],
            ...Object.values(metric.parameters).map((parameter): [string, string] => [
              "Setting",
              `${parameter.label}: ${parameter.default}, between ${parameter.minimum} and ${parameter.maximum}`,
            ]),
            ["Also called", list(metric.also_called)],
            [
              "Reads",
              <ul key="reads">
                {Object.keys(metric.reads).map((table) => (
                  <li key={table}>
                    <Link href={`/catalog?view=tables&table=${table}`} className="link alone">
                      {catalog.tables.find((item) => item.name === table)?.label ?? table}
                    </Link>
                  </li>
                ))}
              </ul>,
            ],
          ]}
        />
        {metric.caveats.length > 0 && (
          <section>
            <h3>Said with every answer</h3>
            <ul className="mt-1 grid gap-1">
              {metric.caveats.map((caveat) => (
                <li key={caveat}>{caveat}</li>
              ))}
            </ul>
          </section>
        )}
        {me.permissions.includes("run_simulator") && (
          <Link href={`/simulator?metric=${metric.name}`} className="button justify-self-start">
            Try a change to it
          </Link>
        )}
      </aside>
    </article>
  );
}

// -- tables ---------------------------------------------------------------------------------------------------------------

function Tables({ catalog, name }: { catalog: Definitions; name: string | null }) {
  const table = catalog.tables.find((item) => item.name === name) ?? (name === null ? busiest(catalog) : undefined);
  return (
    <div className="grid gap-8">
      <section>
        <h2 className="sr-only">How the tables join</h2>
        <JoinGraph catalog={catalog} chosen={table?.name ?? null} />
        {catalog.closed_tables > 0 && (
          <p className="mt-3 text-sm text-soft">Closed to your role: {plural(catalog.closed_tables, "more table")}.</p>
        )}
      </section>
      {table ? <TableDetail key={table.name} table={table} catalog={catalog} /> : <Empty>There is no table called {name} that your role can read.</Empty>}
    </div>
  );
}

function busiest(catalog: Definitions): Table | undefined {
  const joins = (table: Table) => catalog.joins.filter((join) => join.left === table.name || join.right === table.name).length;
  return [...catalog.tables].sort((a, b) => joins(b) - joins(a))[0];
}

function TableDetail({ table, catalog }: { table: Table; catalog: Definitions }) {
  const withheld = table.columns.filter((column) => !column.readable);
  const label = (name: string) => catalog.tables.find((item) => item.name === name)?.label ?? name;
  const joins = catalog.joins.flatMap((join) => {
    if (join.left === table.name) return [{ join, other: join.right }];
    return join.right === table.name ? [{ join, other: join.left }] : [];
  });
  const small = catalog.privacy?.tables.includes(table.name) ? catalog.privacy : null;
  return (
    <article className="grid gap-x-10 gap-y-6 border-t border-line pt-6 xl:grid-cols-[minmax(0,1fr)_24rem]">
      <div className="min-w-0">
        <header className="mb-4 max-w-prose">
          <h2 className="text-xl">
            {table.label} <span className="font-mono text-sm font-normal text-soft">{table.name}</span>
          </h2>
          <p className="mt-1">{table.description}</p>
        </header>
        <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={`Columns of ${table.label}`}>
          <table className="grid-table">
            <thead>
              <tr>
                <th scope="col">Column</th>
                <th scope="col">Meaning</th>
                <th scope="col">Type</th>
                {withheld.length > 0 && <th scope="col">Your role</th>}
              </tr>
            </thead>
            <tbody>
              {table.columns.map((column) => (
                <tr key={column.name} className={column.readable ? "" : "text-soft"}>
                  <th scope="row" className="font-mono text-sm font-normal whitespace-nowrap">
                    {column.name}
                  </th>
                  <td className="min-w-56">
                    {column.description}
                    {Object.keys(column.values).length > 0 && (
                      <span className="block text-sm text-soft">
                        {Object.entries(column.values)
                          .map(([code, meaning]) => `${code} ${meaning}`)
                          .join(", ")}
                      </span>
                    )}
                  </td>
                  <td className="whitespace-nowrap">{column.type}</td>
                  {withheld.length > 0 && (
                    <td className="whitespace-nowrap">
                      {!column.readable && (
                        <Marked icon={<Barred />} tone="text-ink">
                          Withheld, {column.sensitivity === "none" ? "restricted" : column.sensitivity.toUpperCase()}
                        </Marked>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <aside className="grid content-start gap-6">
        {table.default_filters.length > 0 && (
          <section>
            <h3>Every query on it keeps to</h3>
            <ul className="mt-2 grid gap-2">
              {table.default_filters.map((rule) => (
                <li key={rule.id}>
                  <code className="block font-mono text-sm">{rule.sql}</code>
                  <span className="text-soft">{rule.reason}.</span>
                </li>
              ))}
            </ul>
          </section>
        )}
        {(table.aggregation_rules.length > 0 || table.withheld_rows || small) && (
          <section>
            <h3>Good to know</h3>
            <ul className="mt-2 grid gap-2">
              {table.aggregation_rules.map((rule) => (
                <li key={rule}>{rule}.</li>
              ))}
              {table.withheld_rows && <li>Some rows stay closed: {table.withheld_rows}.</li>}
              {small && <li>Numbers about fewer than {small.threshold} people are withheld.</li>}
              {withheld.length > 0 && <li>A star never returns the {plural(withheld.length, "withheld column")}.</li>}
            </ul>
          </section>
        )}
        {joins.length > 0 && (
          <section>
            <h3>Joins</h3>
            <ul className="mt-2 border-t border-line">
              {joins.map(({ join, other }) => (
                <li key={other + join.condition} className="border-b border-line py-2">
                  <Link href={`/catalog?view=tables&table=${other}`} scroll={false} className="link">
                    {label(other)}
                  </Link>{" "}
                  on <span className="font-mono text-sm">{keys(join)}</span>
                  <span className="block text-soft">
                    {words(join.cardinality)}
                    {join.cardinality === "one_to_one" ? "" : join.left === table.name ? ", one of them for each row here" : ", several of them for each row here"}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </aside>
    </article>
  );
}

// -- approved queries -------------------------------------------------------------------------------------------------------

interface QueriesProps {
  verified_queries: VerifiedQuery[];
  hidden: number;
  metrics: Metric[];
  reload: () => void;
}

function Queries({ verified_queries: queries, hidden, metrics, reload }: QueriesProps) {
  const { me } = useSession();
  const approves = me.permissions.includes("approve_verified_queries");
  return (
    <div className="grid gap-4">
      {queries.length === 0 ? (
        <Empty>
          No query is approved yet.{" "}
          {approves ? "Ask a question, and approve the SQL behind its answer." : "Somebody with the right to approve can do so from any answer."}
        </Empty>
      ) : (
        <ul className="border-t border-line">
          {queries.map((query) => (
            <li key={query.id} id={query.id} className="scroll-mt-16 border-b border-line">
              <Query query={query} metrics={metrics} approves={approves} reload={reload} />
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && <p className="text-soft">{plural(hidden, "more approved query", "more approved queries")} read tables that are closed to your role.</p>}
    </div>
  );
}

function standing(query: VerifiedQuery, name: (userId: string) => string): { text: string; bad: boolean } {
  if (query.altered) return { text: "Changed in the database after its approval, so it is not used", bad: true };
  if (query.status !== "active") return { text: query.retired_by ? `Retired by ${name(query.retired_by)}` : "Retired", bad: false };
  if (query.changed_since.length > 0) return { text: `Out of date: ${list(query.changed_since)} changed since`, bad: true };
  return { text: "Answers this question without a model", bad: false };
}

function Query({ query, metrics, approves, reload }: { query: VerifiedQuery; metrics: Metric[]; approves: boolean; reload: () => void }) {
  const { me, token } = useSession();
  const [problem, setProblem] = useState("");
  const [sure, setSure] = useState(false);
  const name = useNames();
  const { text, bad } = standing(query, name);
  const annotated = useMemo(() => annotate(query.sql, { organization: me.tenant_name }), [query.sql, me.tenant_name]);
  const retire = async () => {
    setProblem("");
    try {
      await call(token, `/api/v1/verified-queries/${query.id}/retire`, { method: "POST" });
      reload();
    } catch (reason) {
      setProblem(reason instanceof Error ? reason.message : String(reason));
    }
  };
  return (
    <details>
      <summary className="grid gap-x-6 md:grid-cols-[minmax(0,5fr)_minmax(0,4fr)_max-content]">
        <span className="font-semibold">{query.question}</span>
        <span className={bad ? "text-warn" : "text-soft"}>{text}</span>
        <span className="text-soft tabular-nums">
          {name(query.approved_by)}, {moment(query.approved_at)}
        </span>
      </summary>
      <div className="grid gap-4 ps-5 pb-6">
        {query.note && <p className="max-w-prose">{query.note}</p>}
        <p className="text-soft">
          Asked by {name(query.asked_by)}
          {query.edited && ", edited before the approval"}
          {query.metrics.length > 0 && `. It rests on ${list(query.metrics.map((id) => metrics.find((one) => one.name === id)?.label ?? id))}`}.
        </p>
        <SqlView of={annotated} label="Approved SQL" />
        <div className="flex flex-wrap items-center gap-3">
          {approves &&
            query.status === "active" &&
            (sure ? (
              <>
                <p>The model answers this question again from then on.</p>
                <button type="button" className="button button-main" onClick={retire}>
                  Retire it
                </button>
                <button type="button" className="button" autoFocus onClick={() => setSure(false)}>
                  Keep it
                </button>
              </>
            ) : (
              <button type="button" className="button" onClick={() => setSure(true)}>
                Retire this query
              </button>
            ))}
          <CopyButton text={query.sql} />
          {problem && (
            <p role="alert" className="text-bad">
              {problem}
            </p>
          )}
        </div>
      </div>
    </details>
  );
}
