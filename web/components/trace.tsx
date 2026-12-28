"use client";

import Link from "next/link";
import { useMemo, useState, type ReactNode } from "react";

import { download } from "@/lib/api";
import { diffLines } from "@/lib/diff";
import { duration, moment, money, percent, plural, words } from "@/lib/format";
import { annotate, type Sources } from "@/lib/notes";
import { STAGE } from "@/lib/stages";
import type { Step, Trace as TraceData, Violation } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { bars, repairs } from "@/lib/waterfall";
import { Approval } from "./approval";
import { Facts } from "./facts";
import { Barred, Marked, Warning } from "./icons";
import { useNames, useSession } from "./session";
import { DiffView, SqlView, Ticked } from "./sql-view";
import { Failure, Loading, Outcome } from "./states";
import { PacketCheckForm, Seals } from "./traces";

export function Trace({ runId }: { runId: string }) {
  const { me } = useSession();
  const trace = useApi<TraceData>(`/api/v1/runs/${encodeURIComponent(runId)}/trace`);
  if (trace.data) return <Whole trace={trace.data} />;
  if (trace.error)
    return (
      <Failure
        what={trace.error.status === 404 ? `${me.display_name} has no such run` : "The trace did not load"}
        error={trace.error}
        retry={trace.error.status === 404 ? undefined : trace.reload}
      />
    );
  return <Loading what="the trace" rows={10} />;
}

function Whole({ trace: { run, steps, seals } }: { trace: TraceData }) {
  const found = useMemo(() => repairs(steps), [steps]);
  const [chosen, setChosen] = useState(() => found[0]?.at ?? steps.find((step) => step.status !== "ok")?.seq ?? steps[0]?.seq ?? 0);
  const step = steps.find((item) => item.seq === chosen);
  const name = useNames();
  return (
    <div className="grid gap-6">
      <header className="grid gap-1 border-b border-line pb-5">
        <h1 className="text-xl wrap-anywhere">{run.question}</h1>
        <p className="flex flex-wrap items-baseline gap-x-6 gap-y-1 text-soft">
          <Outcome status={run.status} code={run.stop?.code} />
          <span>
            {name(run.user_id)}, {moment(run.created_at)}
          </span>
          <span>
            {plural(steps.length, "step")} in {duration(run.latency_ms)}
          </span>
          <span>{cost(run)}</span>
          {run.revealed && (
            <Marked icon={<Warning />} tone="text-warn">
              Restricted data opened for: {run.purpose}
            </Marked>
          )}
          <Link href={`/copilot?run=${run.id}`} className="link alone text-ink">
            {run.status === "COMPLETED" ? "Open the answer" : "Open the refusal"}
          </Link>
        </p>
      </header>
      <div className="grid gap-x-10 gap-y-8 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <div className="grid min-w-0 content-start gap-8">
          <Waterfall steps={steps} total={run.latency_ms} chosen={chosen} onChoose={setChosen} />
          <section className="grid gap-3">
            <h2>Seals</h2>
            <Seals of={seals} />
            <Packet runId={run.id} />
          </section>
          <Approval run={run} />
        </div>
        {step && <Detail key={step.seq} step={step} steps={steps} />}
      </div>
    </div>
  );
}

function cost(run: TraceData["run"]): string {
  if (run.models.length === 0) return "No model was asked";
  return `${money(run.cost_usd)} for ${run.models.join(" and ")}`;
}

// -- the steps on one time axis ---------------------------------------------------------------------------------------------

function Waterfall({ steps, total, chosen, onChoose }: { steps: Step[]; total: number; chosen: number; onChoose: (seq: number) => void }) {
  const { bars: rows, end } = bars(steps, total);
  return (
    <section>
      <h2 className="mb-2">Steps</h2>
      <ol className="border-t border-line">
        {rows.map(({ step, start, size }) => (
          <li key={step.seq} className="border-b border-line">
            <button
              type="button"
              aria-pressed={step.seq === chosen}
              onClick={() => onChoose(step.seq)}
              className="grid w-full grid-cols-[5.5rem_minmax(0,1fr)_4rem] items-center gap-x-3 py-2 text-start hover:bg-wash aria-pressed:bg-wash"
            >
              <span className={step.seq === chosen ? "font-semibold" : ""}>{STAGE[step.state]}</span>
              <span aria-hidden="true" className="relative h-3">
                <span className="absolute inset-x-0 top-1/2 h-px bg-line" />
                <span
                  className={`absolute top-0 h-3 rounded-e ${step.status === "ok" ? (step.seq === chosen ? "bg-ink" : "bg-rest") : "bg-bad"}`}
                  style={{ insetInlineStart: `${start * 100}%`, width: `max(3px, ${size * 100}%)` }}
                />
              </span>
              <span className="text-end tabular-nums">{duration(step.latency_ms)}</span>
              {step.status !== "ok" && <span className="col-span-2 col-start-2 text-sm text-bad">{trouble(step)}</span>}
            </button>
          </li>
        ))}
      </ol>
      <p className="flex justify-between ps-25 pe-19 pt-1 text-xs text-soft tabular-nums" aria-hidden="true">
        <span>0</span>
        <span>{duration(end)}</span>
      </p>
    </section>
  );
}

function trouble({ status, state }: Step): string {
  if (status === "retry") return state === "EXECUTE" ? "The database refused the query" : "Sent back to the model";
  return status === "blocked" ? "Stopped here" : "Failed here";
}

function Packet({ runId }: { runId: string }) {
  const { token } = useSession();
  const [problem, setProblem] = useState("");
  const save = async (format: "json" | "markdown") => {
    setProblem("");
    try {
      await download(token, `/api/v1/runs/${encodeURIComponent(runId)}/audit-packet?format=${format}`);
    } catch (reason) {
      setProblem(reason instanceof Error ? reason.message : String(reason));
    }
  };
  return (
    <div className="grid gap-5">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="button" onClick={() => save("json")}>
          Download the audit packet
        </button>
        <button type="button" className="link alone px-1 text-soft hover:text-ink" onClick={() => save("markdown")}>
          As Markdown
        </button>
        {problem && (
          <p role="alert" className="text-bad">
            {problem}
          </p>
        )}
      </div>
      <PacketCheckForm />
    </div>
  );
}

// -- one step ------------------------------------------------------------------------------------------------------------------

type Loose = Record<string, any>; // every state has a shape of its own, see src/metricpilot/agent/workflow.py

function Detail({ step, steps }: { step: Step; steps: Step[] }) {
  const attempt = steps.some((other) => other.attempt > 1) ? `, attempt ${step.attempt}` : "";
  return (
    <section aria-label="The chosen step" className="min-w-0 lg:border-s lg:border-line lg:ps-10">
      <h2 className="text-xl">
        {STAGE[step.state]}
        <span className="font-normal text-soft">{attempt}</span>
      </h2>
      {step.detail ? (
        <>
          <p className="mt-1 mb-5 max-w-prose wrap-anywhere">
            <Ticked text={step.title} />
          </p>
          <Contents step={step} steps={steps} />
        </>
      ) : (
        <p className="mt-1 max-w-prose text-soft">Its contents rest on data that your role does not read. Its time and its seal are on record.</p>
      )}
      <p className="mt-6 border-t border-line pt-3 text-xs wrap-anywhere text-soft">
        Sealed as <span className="font-mono">{step.seal}</span>
      </p>
    </section>
  );
}

function Contents({ step, steps }: { step: Step; steps: Step[] }) {
  const detail = step.detail as Loose;
  switch (step.state) {
    case "SCHEMA_LINK":
      return <Linking detail={detail} />;
    case "PLAN_SQL":
      return <Planning detail={detail} />;
    case "AST_VALIDATE":
      return <Checking detail={detail} said={step.title} />;
    case "EXECUTE":
      return <Running detail={detail} />;
    case "SELF_HEAL":
      return <Repair step={step} steps={steps} />;
    case "K_ANONYMITY_CHECK":
      return (
        <Facts
          of={[
            ["Threshold", detail.configured ? `${detail.threshold} ${detail.label}` : null],
            ["Numbers withheld", detail.applied ? detail.masked_cells : null],
            ["Withheld with them", detail.complementary_cells > 0 ? `${detail.complementary_cells}, so that no total gives them away` : null],
            ["Rows left out", detail.withheld_rows || null],
          ]}
        />
      );
    case "CHART_SPEC":
      return (
        <Facts
          of={[
            ["Form", words(detail.chart.kind)],
            ["Because", detail.chart.reason],
            ["Headline", detail.headline],
          ]}
        />
      );
  }
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-6 min-w-0 first:mt-0">
      <h3 className="mb-2">{title}</h3>
      {children}
    </section>
  );
}

function Sql({ sql, label, ...more }: { sql: string; label: string } & Omit<Sources, "organization">) {
  const { me } = useSession();
  const { rewrites, privacy, refusals, said } = more;
  const annotated = useMemo(
    () => annotate(sql, { organization: me.tenant_name, rewrites, privacy, refusals, said }),
    [sql, me.tenant_name, rewrites, privacy, refusals, said],
  );
  return <SqlView of={annotated} label={label} />;
}

function Linking({ detail }: { detail: Loose }) {
  const hits = detail.hits as { id: string; kind: string; score: number }[];
  return (
    <>
      <Block title="Shown to the model">
        <ul className="border-t border-line">
          {(detail.tables as { name: string; via: string; columns: string[] }[]).map((table) => (
            <li key={table.name} className="grid grid-cols-[11rem_minmax(0,1fr)] gap-x-4 border-b border-line py-2">
              <Link href={`/catalog?view=tables&table=${table.name}`} className="link alone justify-self-start font-mono text-sm">
                {table.name}
              </Link>
              <span className="text-soft">
                {plural(table.columns.length, "column")}
                {table.via !== "match" && `, ${words(table.via).toLowerCase()}`}
              </span>
            </li>
          ))}
        </ul>
      </Block>
      <Block title="Best matches for the question">
        <table className="grid-table">
          <thead>
            <tr>
              <th scope="col">Entry</th>
              <th scope="col" className="num">
                Score
              </th>
            </tr>
          </thead>
          <tbody>
            {hits.map((hit) => (
              <tr key={hit.id}>
                <td className="font-mono text-sm wrap-anywhere">{hit.id.split(":").at(-1)}</td>
                <td className="num">{hit.score.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Block>
      <p className="mt-3 text-soft">
        Ranked with {detail.embedder} and {detail.reranker}, among entries that this role may read.
      </p>
    </>
  );
}

function Planning({ detail }: { detail: Loose }) {
  const name = useNames();
  if (detail.verified_query_id)
    return (
      <>
        <p className="mb-5">
          {name(detail.approved_by)} approved this SQL on {moment(detail.approved_at)}. No model was asked.
        </p>
        <Sql sql={detail.sql} label="Approved SQL" />
      </>
    );
  const cached = detail.cache_read_tokens / detail.input_tokens;
  return (
    <>
      <Facts
        of={[
          ["Model", `${detail.model}${detail.simulated ? ", an offline stand-in" : ""}`],
          ["Why this one", detail.route?.length ? words(detail.route.join(", ")) : null],
          ["Read", `${detail.input_tokens.toLocaleString("en-US")} tokens${cached > 0 ? `, ${percent(cached, 0)} from the cache` : ""}`],
          ["Wrote", `${detail.output_tokens.toLocaleString("en-US")} tokens`],
          [detail.simulated ? "Assumed for a real model" : "Took", `${duration(detail.model_ms)}, ${money(detail.cost_usd)}`],
          ["Fallback", detail.fallback_used ? "The provider answered with its fallback model" : null],
          ["Could not answer", detail.cannot_answer && <Ticked key="why" text={detail.cannot_answer} />],
        ]}
      />
      {detail.sql && (
        <Block title="The SQL it wrote">
          <Sql sql={detail.sql} label="SQL of the model" />
        </Block>
      )}
      {detail.prompt && (
        <details className="mt-6">
          <summary className="font-semibold">The prompt</summary>
          <pre className="sql-code max-h-96 overflow-y-auto whitespace-pre-wrap" tabIndex={0} role="region" aria-label="The prompt">
            {detail.prompt}
          </pre>
        </details>
      )}
    </>
  );
}

function Checking({ detail, said }: { detail: Loose; said: string }) {
  const advice = detail.advice as Violation[];
  return (
    <>
      {advice.length > 0 && (
        <ul className="mb-6 border-t border-line">
          {advice.map((item) => (
            <li key={item.code + item.message} className="border-b border-line py-2">
              {item.message !== said && <Ticked text={item.message} />}
              <span className="block font-mono text-sm text-soft">{item.code}</span>
            </li>
          ))}
        </ul>
      )}
      {detail.governed_sql ? (
        <Block title="The SQL after the guard">
          <Sql sql={detail.governed_sql} label="SQL after the guard" rewrites={detail.rewrites} privacy={detail.k_anonymity} />
        </Block>
      ) : (
        <Block title="The SQL it stopped">
          <Sql sql={detail.sql} label="SQL that was stopped" refusals={detail.violations} said={said} />
        </Block>
      )}
    </>
  );
}

function Running({ detail }: { detail: Loose }) {
  return (
    <Facts
      of={[
        ["Database", detail.dialect === "duckdb" ? "DuckDB, read-only" : "PostgreSQL, as a reader"],
        ["Its answer", detail.error && <span className="font-mono text-sm wrap-anywhere text-bad">{detail.error}</span>],
        ["Rows", detail.rows],
        ["Largest step in its plan", detail.plan_rows === undefined ? null : `${detail.plan_rows.toLocaleString("en-US")} rows`],
        ["Time in the database", detail.warehouse_ms === undefined ? null : duration(detail.warehouse_ms)],
        ["Cut off", detail.truncated ? "Yes, at the row limit" : null],
      ]}
    />
  );
}

function Repair({ step, steps }: { step: Step; steps: Step[] }) {
  const repair = repairs(steps).find((item) => item.at === step.seq);
  const lines = useMemo(() => (repair?.after ? diffLines(repair.before, repair.after) : null), [repair?.before, repair?.after]);
  if (!repair) return null;
  const outcome = steps.find((other) => other.seq > step.seq && other.state === "EXECUTE");
  const database = step.detail?.cause === "warehouse";
  return (
    <>
      <Block title={database ? "What the database said" : "What the guard said"}>
        <ul className="grid gap-1">
          {repair.problems.map((problem) => (
            <li key={problem} className={`wrap-anywhere text-bad ${database ? "font-mono text-sm" : ""}`}>
              {database ? problem : <Ticked text={problem} />}
            </li>
          ))}
        </ul>
      </Block>
      {lines ? (
        <Block title="What the model changed">
          <DiffView lines={lines} around={12} label="The query before and after the repair" />
        </Block>
      ) : (
        <p className="mt-6">
          <Marked icon={<Barred />}>The model knew no better query.</Marked>
        </p>
      )}
      {outcome && (
        <p className="mt-4">
          {outcome.status !== "ok"
            ? "The next query failed as well."
            : `${lines ? "The repaired query ran" : "The earlier one ran as it was"}: ${outcome.title}.`}
        </p>
      )}
    </>
  );
}
