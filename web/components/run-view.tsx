"use client";

import Link from "next/link";
import { useMemo, useState } from "react";

import { duration, plural, words } from "@/lib/format";
import { annotate, rulesOf } from "@/lib/notes";
import type { Catalog, Run } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { Approval } from "./approval";
import { Choice } from "./choice";
import { Figure, ResultView } from "./result-view";
import { useSession } from "./session";
import { CopyButton, Legend, SqlView, Ticked } from "./sql-view";
import { Outcome } from "./states";

/** The answer on one side, the SQL behind it on the other. */
export function RunView({ run }: { run: Run }) {
  return (
    <div className="grid gap-x-10 gap-y-8 lg:grid-cols-[minmax(0,5fr)_minmax(0,8fr)]">
      {run.status === "COMPLETED" ? <Answered run={run} /> : <Refused run={run} />}
      <SqlPanel run={run} />
    </div>
  );
}

function Answered({ run }: { run: Run }) {
  const { answer, result } = run;
  if (!answer || !result) return <p>This answer rests on data that your role does not read.</p>;
  return (
    <article className="grid content-start gap-5">
      <header>
        <h2 className="text-xl text-pretty">
          {answer.chart.kind === "kpi_card" && result.rows.length > 0 ? <Figure result={result} answer={answer} /> : answer.headline}
        </h2>
        {answer.points.map((point) => (
          <p key={point} className="mt-1">
            {point}
          </p>
        ))}
      </header>
      <ResultView key={run.id} result={result} answer={answer} />
      {answer.caveats.length > 0 && (
        <section>
          <h3>How it was counted</h3>
          <ul className="mt-1 grid gap-1">
            {answer.caveats.map((caveat) => (
              <li key={caveat.code + caveat.message}>
                <Ticked text={caveat.message} />
              </li>
            ))}
          </ul>
        </section>
      )}
      <Facts run={run} />
    </article>
  );
}

function Facts({ run }: { run: Run }) {
  return (
    <div className="grid gap-3 border-t border-line pt-4">
      <Approval run={run} />
      {run.revealed && <p>Restricted data was open for this question. Purpose on record: {run.purpose}</p>}
      <p className="text-soft">
        {plural(run.step_count, "step")} in {duration(run.latency_ms)}
        {run.attempts > 1 && `, ${plural(run.attempts - 1, "repair")}`}.{" "}
        <Link href={`/traces/${run.id}`} className="link text-ink">
          Open the trace
        </Link>
      </p>
    </div>
  );
}

function Refused({ run }: { run: Run }) {
  const { me } = useSession();
  const code = run.stop?.code ?? "";
  return (
    <article className="grid content-start gap-5">
      <header>
        <p className="font-semibold">
          <Outcome status={run.status} code={code} />
        </p>
        <h2 className="mt-1 text-xl text-pretty">{run.stop?.message ?? "This run ended without an answer."}</h2>
      </header>
      {code === "not_answerable" ? (
        <p>
          {run.stop?.model_note} The{" "}
          <Link href="/catalog" className="link">
            catalog
          </Link>{" "}
          lists the {plural(me.tables, "table")} that your role reads and the metrics that rest on them.
        </p>
      ) : (
        run.status === "BLOCKED" && (
          <>
            {!run.executed_sql && <p>The warehouse never saw this statement.</p>}
            {(code === "wildcard_restricted" || code === "restricted_column") && run.generated_sql && <Readable sql={run.generated_sql} />}
          </>
        )
      )}
      {run.status === "FAILED" && (
        <p>
          The service tried {plural(run.attempts, "time")} and stopped. Nothing was guessed: {words(code).toLowerCase()} is on record, and asking in other
          words can help.
        </p>
      )}
      <Facts run={run} />
    </article>
  );
}

/** Names the columns that would have worked, for the tables in the refused statement. */
function Readable({ sql }: { sql: string }) {
  const catalog = useApi<Catalog>("/api/v1/semantic/catalog");
  const tables = catalog.data?.tables.filter((table) => new RegExp(`\\b${table.name}\\b`, "i").test(sql)) ?? [];
  return tables.map((table) => (
    <section key={table.name}>
      <h3>
        What your role reads in{" "}
        <Link href={`/catalog?view=tables&table=${table.name}`} className="link font-mono text-sm">
          {table.name}
        </Link>
      </h3>
      <ul className="mt-2 border-t border-line">
        {table.columns
          .filter((column) => column.readable)
          .map((column) => (
            <li key={column.name} className="grid grid-cols-[8rem_minmax(0,1fr)] items-baseline gap-x-4 border-b border-line py-1.5">
              <code className="font-mono text-sm">{column.name}</code>
              <span className="text-soft">{column.description}</span>
            </li>
          ))}
      </ul>
    </section>
  ));
}

export function SqlPanel({ run }: { run: Run }) {
  const { me } = useSession();
  const [view, setView] = useState<"governed" | "model">("governed");
  const governed = view === "governed" && run.governed_sql !== null;
  const sql = governed ? run.governed_sql : run.generated_sql;
  const annotated = useMemo(() => {
    if (!sql) return null;
    const { verdict } = run;
    return annotate(sql, {
      organization: me.tenant_name,
      rewrites: governed ? verdict?.rewrites : [],
      privacy: governed ? verdict?.k_anonymity : null,
      rules: verdict ? rulesOf(verdict) : [],
      refusals: run.governed_sql === null ? verdict?.violations : [],
      said: run.stop?.message,
    });
  }, [run, sql, governed, me.tenant_name]);
  if (!sql || !annotated) return null;

  return (
    <section className="grid min-w-0 content-start gap-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2>{run.governed_sql ? "The SQL behind it" : "The SQL that was stopped"}</h2>
        {run.governed_sql && (
          <Choice
            label="Show the SQL"
            options={[
              ["governed", "As it ran"],
              ["model", run.verified_query_id ? "As approved" : "As the model wrote it"],
            ]}
            value={view}
            onChange={setView}
          />
        )}
        <span className="ms-auto">
          <CopyButton text={sql} />
        </span>
      </div>
      <SqlView of={annotated} label="SQL" />
      <Legend of={annotated} />
      {annotated.unplaced.length > 0 && <p className="text-xs text-soft">Also applied: {annotated.unplaced.join(" ")}</p>}
    </section>
  );
}
