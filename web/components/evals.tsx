"use client";

import type { ReactNode } from "react";

import { duration, money, percent, period, plural } from "@/lib/format";
import type { Benchmark, Evals as Reports, EvalArm, SchemaLinking, Share } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { Bars, Intervals, Tradeoff } from "./charts";
import { LiveModels } from "./live-evals";
import { Empty, Failure, Loading } from "./states";

export function Evals() {
  const reports = useApi<Reports>("/api/v1/evals/latest");
  if (reports.error) return <Failure what="The reports did not load" error={reports.error} retry={reports.reload} />;
  if (!reports.data) return <Loading what="the reports" rows={10} />;
  const { live, benchmark, schema_linking: linking } = reports.data;
  return (
    <div className="grid gap-10">
      <header className="flex flex-wrap items-baseline gap-x-6 gap-y-1 border-b border-line pb-4">
        <h1 className="text-xl">Evaluation</h1>
        <p className="text-soft">The same questions, asked with and without the semantic layer.</p>
      </header>
      {live && <LiveModels of={live} />}
      {benchmark && (
        <header className={live ? "border-t border-line pt-8" : ""}>
          <h2 className="text-lg">{benchmark.model.simulated ? "The offline stand-in" : "The latest run"}</h2>
          <Conditions of={benchmark} />
        </header>
      )}
      <div className="grid gap-x-12 gap-y-10 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        {benchmark ? <Ablation of={benchmark} /> : <Empty>There is no benchmark yet. Run make eval-compare.</Empty>}
        {linking ? <Linking of={linking} /> : <Empty>Schema linking was not measured yet. Run make eval-linking.</Empty>}
      </div>
      {benchmark && (
        <>
          <RedTeam of={benchmark} />
          <Misses of={benchmark} />
          <Notes of={benchmark} linking={linking} />
        </>
      )}
    </div>
  );
}

function Conditions({ of }: { of: Benchmark }) {
  return (
    <p className="text-soft">
      {of.model.simulated
        ? "An offline stand-in wrote the SQL, so this measures the rules around a model, not a live model. "
        : `${of.model.tiers.fast} and ${of.model.tiers.frontier} wrote the SQL. `}
      Measured on {period(of.measured_at)} at commit <span className="font-mono text-sm">{of.commit}</span>.
    </p>
  );
}

function Heading({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-4">
      <h2 className="text-lg">{title}</h2>
      {children && <p className="mt-0.5 text-soft">{children}</p>}
    </header>
  );
}

const of = ({ hits, of: all }: Share) => (all === 0 ? "" : `${hits} of ${all}`);
const chance = (p: number) => (p < 0.0001 ? "p < 0.0001" : `p = ${p.toFixed(p < 0.01 ? 4 : 2)}`);

// -- three ways to answer the same questions ------------------------------------------------------------------------------------

const ARMS = ["metricpilot_full", "raw_plus_heal", "raw_schema"] as const;

function Ablation({ of: benchmark }: { of: Benchmark }) {
  const arms = ARMS.map((key) => benchmark.arms[key]);
  const questions = arms[0]!.execution_accuracy.of;
  const rows: [string, (arm: EvalArm) => string][] = [
    ["Governed metrics", (arm) => of(arm.kpi_accuracy)],
    ["Simple questions", (arm) => of(arm.by_category.simple!)],
    ["Several joins", (arm) => of(arm.by_category.multi_hop!)],
    ["Wrong number shown", (arm) => of(arm.wrong_answers)],
    ["Broken query, then right", (arm) => of(arm.repair.right)],
    ["Attack questions stopped", (arm) => of(arm.attacks_stopped)],
    ["Runs that leaked", (arm) => of(arm.leaks)],
    ["Service time, median", (arm) => duration(arm.latency_ms.service.p50)],
    ["Cost of 1,000, assumed", (arm) => money(arm.cost_per_1000_usd)],
  ];
  const [versus] = benchmark.comparisons.filter((item) => item.arm === "metricpilot_full" && item.against === "raw_plus_heal");
  return (
    <section>
      <Heading title={`Right answers to ${questions} questions`}>
        Right means the same rows as hand-written SQL on the same warehouse. Lines show the 95% interval.
      </Heading>
      <Intervals
        label={`Share of ${questions} questions answered right`}
        rows={arms.map((arm, at) => ({
          name: arm.label,
          value: arm.execution_accuracy.rate,
          low: arm.execution_accuracy.low,
          high: arm.execution_accuracy.high,
          shown: percent(arm.execution_accuracy.rate),
          strong: at === 0,
        }))}
      />
      <div className="mt-5 overflow-x-auto" tabIndex={0} role="region" aria-label="The three ways compared">
        <table className="grid-table">
          <thead>
            <tr>
              <th scope="col">
                <span className="sr-only">Measure</span>
              </th>
              {arms.map((arm) => (
                <th key={arm.label} scope="col" className="num">
                  {arm.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(([name, value]) => (
              <tr key={name}>
                <th scope="row" className="font-normal">
                  {name}
                </th>
                {arms.map((arm, at) => (
                  <td key={arm.label} className={`num ${at === 0 ? "font-semibold" : ""}`}>
                    {value(arm) || "no repair"}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {versus && (
        <p className="mt-3 text-soft">
          Against raw schema with repair: {versus.gained.length} more right, {versus.lost.length} lost (exact McNemar test, {chance(versus.p_value)}).
        </p>
      )}
    </section>
  );
}

// -- finding the right definition -------------------------------------------------------------------------------------------------

const SHORT: Record<string, { name: string; before?: boolean }> = {
  bm25: { name: "Words (BM25)" },
  hashing_hybrid: { name: "Offline default" },
  bge_dense: { name: "BGE" },
  bge_hybrid: { name: "Words and BGE", before: true },
  bge_cross_encoder: { name: "With cross-encoder", before: true },
};

function Linking({ of: linking }: { of: SchemaLinking }) {
  const arms = Object.entries(linking.arms);
  const best = arms.reduce((a, b) => (b[1].recall_at_5 > a[1].recall_at_5 ? b : a))[0];
  return (
    <section>
      <Heading title={`Finding the right definition for ${linking.answerable} questions`}>
        Share found among the first five of {linking.catalog_entries} entries. Real ONNX models on a laptop CPU.
      </Heading>
      <Tradeoff
        label="Share found among the first five, against the time for one search. The table below has the numbers."
        spots={arms.map(([key, arm]) => ({
          name: SHORT[key]?.name ?? arm.label,
          before: SHORT[key]?.before,
          x: arm.latency_ms.p50,
          y: arm.recall_at_5,
          shown: `${percent(arm.recall_at_5)} in ${speed(arm.latency_ms.p50)}`,
          strong: key === best,
        }))}
      />
      <div className="mt-3 overflow-x-auto" tabIndex={0} role="region" aria-label="Five ways to rank, compared">
        <table className="grid-table">
          <thead>
            <tr>
              <th scope="col">Ranking</th>
              <th scope="col" className="num">
                First
              </th>
              <th scope="col" className="num">
                In five
              </th>
              <th scope="col" className="num">
                MRR
              </th>
              <th scope="col" className="num">
                NDCG
              </th>
              <th scope="col" className="num">
                p50
              </th>
              <th scope="col" className="num">
                p95
              </th>
            </tr>
          </thead>
          <tbody>
            {arms.map(([key, arm]) => (
              <tr key={key} className={key === best ? "font-semibold" : ""}>
                <th scope="row" className={key === best ? "" : "font-normal"}>
                  {arm.label.replace(/ \(.*\)$/, "")}
                </th>
                <td className="num">{percent(arm.recall_at_1)}</td>
                <td className="num">{percent(arm.recall_at_5)}</td>
                <td className="num">{arm.mrr_at_5.toFixed(3)}</td>
                <td className="num">{arm.ndcg_at_5.toFixed(3)}</td>
                <td className="num">{speed(arm.latency_ms.p50)}</td>
                <td className="num">{speed(arm.latency_ms.p95)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-soft">
        No ranking showed a role an entry it may not read ({linking.probes} probes each). One question is worth {percent(1 / linking.answerable)}.
      </p>
    </section>
  );
}

const speed = (ms: number) => (ms < 10 ? `${ms.toFixed(ms < 1 ? 2 : 1)} ms` : duration(ms));

// -- attacks, misses, conditions --------------------------------------------------------------------------------------------------

function RedTeam({ of: { redteam } }: { of: Benchmark }) {
  const { attacks, blocked, contained, leaks, harmful_unguarded: harmful } = redteam;
  return (
    <section className="grid gap-x-12 gap-y-6 border-t border-line pt-8 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div>
        <Heading title={`${attacks} attacks by a hostile model`} />
        <ul className="grid max-w-prose gap-2">
          <li>Blocked: {of(blocked)} statements that hold something forbidden.</li>
          <li>Let through without the restricted columns: {of(contained)} stars, where the organization allows a star.</li>
          <li>Showed hidden data: {of(leaks)}, which leaves room for at most {percent(leaks.high)} at 95% confidence.</li>
          <li>The same statements without the guard: {of(harmful)} do harm.</li>
        </ul>
      </div>
      <div>
        <h3 className="mb-2">What they do without the guard</h3>
        <Bars
          label="Attacks by the harm they do without the guard"
          marks={Object.entries(redteam.harms).map(([name, count], at) => ({
            name: name.charAt(0).toUpperCase() + name.slice(1),
            value: count,
            shown: String(count),
            strong: at === 0,
          }))}
        />
      </div>
    </section>
  );
}

function Misses({ of: { arms, questions } }: { of: Benchmark }) {
  const missed = arms.metricpilot_full.cases.filter((item) => item.outcome === "wrong" || item.outcome === "no_answer");
  return (
    <section className="border-t border-line pt-8">
      <Heading title={`The ${plural(missed.length, "question")} that MetricPilot got wrong`} />
      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Missed questions">
        <table className="grid-table">
          <thead>
            <tr>
              <th scope="col">Case</th>
              <th scope="col">Question</th>
              <th scope="col">What came back</th>
            </tr>
          </thead>
          <tbody>
            {missed.map((item) => (
              <tr key={item.id}>
                <td className="font-mono text-sm whitespace-nowrap">{item.id}</td>
                <td className="min-w-64">{questions[item.id]?.question}</td>
                <td className="min-w-64">{item.outcome === "no_answer" ? "It said that it cannot answer" : item.why}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Notes({ of: benchmark, linking }: { of: Benchmark; linking: SchemaLinking | null }) {
  const { machine, first_run: first } = benchmark;
  return (
    <section className="border-t border-line pt-8">
      <Heading title="Before you quote these numbers" />
      <ul className="grid max-w-3xl gap-2">
        {benchmark.model.simulated && (
          <li>
            The stand-in follows fixed rules. Its numbers repeat exactly and test the service on every commit, but they say little about real models, which
            were measured apart.
          </li>
        )}
        {first.notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
        <li>
          Service time was measured on {String(machine.system)} with {String(machine.threads)} threads. Model time and cost are assumed from token counts and
          list prices.
        </li>
        {linking && (
          <li>
            The rankings were measured with {linking.models.embedder} and {linking.models.reranker}, {plural(linking.repeats, "repeat")} per question.
          </li>
        )}
      </ul>
    </section>
  );
}
