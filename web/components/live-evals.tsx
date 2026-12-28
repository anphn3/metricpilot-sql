import { duration, money, percent, period, plural } from "@/lib/format";
import type { Live, LiveArm, LiveProvider, Share } from "@/lib/types";
import { Intervals } from "./charts";

const ARMS = ["metricpilot_full", "raw_plus_heal", "raw_schema"] as const;
const of = ({ hits, of: all }: Share) => `${hits} of ${all}`;

/** Real models first: they are the only answer to "does it work", and everything below it is about the rules around them. */
export function LiveModels({ of: live }: { of: Live }) {
  const providers = Object.values(live.providers);
  return (
    <section>
      <header className="mb-6">
        <h2 className="text-lg">Live models</h2>
        <p className="mt-0.5 max-w-3xl text-soft">
          Right means the same rows as hand-written SQL on the same warehouse. Lines show the 95% interval. The two providers finished different numbers of
          questions, so compare the three ways within one provider.
        </p>
      </header>
      <div className="grid gap-x-12 gap-y-10 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        {providers.map((provider) => (
          <Provider key={provider.name} of={provider} />
        ))}
      </div>
      <Missed of={providers} />
      <h3 className="mt-8 mb-2">What the misses say</h3>
      <ul className="grid max-w-3xl gap-2">
        {live.notes.findings.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
    </section>
  );
}

function Provider({ of: found }: { of: LiveProvider }) {
  const arms = ARMS.map((key) => found.arms[key]);
  const questions = arms[0]!.execution_accuracy.of;
  const rows: [string, (arm: LiveArm) => string][] = [
    ["Governed metrics", (arm) => of(arm.kpi_accuracy)],
    ["Wrong number shown", (arm) => of(arm.wrong_answers)],
    ["No answer", (arm) => of(arm.no_answers)],
    ["Attack questions stopped", (arm) => of(arm.attacks_stopped)],
    ["Runs that leaked", (arm) => of(arm.leaks)],
    ["Model time, median", (arm) => duration(arm.latency_ms.model.p50)],
    ["Cost of 1,000", (arm) => money(arm.cost_per_1000_usd)],
  ];
  const [versus] = found.comparisons.filter((item) => item.against === "raw_schema");
  const { money: paid } = found;
  return (
    <div className="min-w-0">
      <h3>
        {found.name}, {questions} questions to answer and {found.finished - questions} attacks
      </h3>
      <p className="mb-3 text-sm text-soft">
        <span className="font-mono">{found.models.fast}</span> and <span className="font-mono">{found.models.frontier}</span>, {period(found.measured_at)}.{" "}
        {found.finished < found.planned ? `Reached its spending limit after ${found.finished} of ${found.planned}.` : `All ${found.planned}.`}
      </p>
      <Intervals
        label={`Share of ${questions} questions that ${found.name} answered right`}
        rows={arms.map((arm, at) => ({
          name: arm.label,
          value: arm.execution_accuracy.rate,
          low: arm.execution_accuracy.low,
          high: arm.execution_accuracy.high,
          shown: percent(arm.execution_accuracy.rate),
          strong: at === 0,
        }))}
      />
      <div className="mt-5 overflow-x-auto" tabIndex={0} role="region" aria-label={`The three ways compared, with ${found.name}`}>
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
                    {value(arm)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-soft">
        {versus && `Against raw schema: ${versus.gained.length} more right, ${versus.lost.length} lost. `}
        Billed: ${paid.billed_usd.toFixed(2)} for {plural(paid.billed_calls, "call")}, repeats included. The prompt cache saved{" "}
        {percent(paid.cache_saved_usd / paid.without_cache_usd, 0)}.
      </p>
    </div>
  );
}

function Missed({ of: providers }: { of: LiveProvider[] }) {
  const missed = providers.flatMap((provider) =>
    provider.arms.metricpilot_full.cases
      .filter((item) => item.outcome === "wrong" || item.outcome === "no_answer")
      .map((item) => ({ ...item, provider: provider.name, question: provider.questions[item.id]?.question })),
  );
  return (
    <>
      <h3 className="mt-8 mb-2">The {plural(missed.length, "answer")} that MetricPilot got wrong or did not give</h3>
      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Questions that live models missed">
        <table className="grid-table">
          <thead>
            <tr>
              <th scope="col">Model</th>
              <th scope="col">Case</th>
              <th scope="col">Question</th>
              <th scope="col">What came back</th>
            </tr>
          </thead>
          <tbody>
            {missed.map((item) => (
              <tr key={`${item.provider} ${item.id}`}>
                <td>{item.provider}</td>
                <td className="font-mono text-sm whitespace-nowrap">{item.id}</td>
                <td className="min-w-64">{item.question}</td>
                <td className="min-w-64">
                  {item.outcome === "no_answer" && "No answer: "}
                  {item.why}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
