"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { ApiError, call } from "@/lib/api";
import { duration, list, moment, money, plural, words } from "@/lib/format";
import type { Audit, PacketCheck, RunRow, RunStatus, SealReport } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { Facts } from "./facts";
import { Barred, Check, Marked, Warning } from "./icons";
import { useNames, useSession } from "./session";
import { Empty, Failure, Loading, Outcome } from "./states";
import { Tabs } from "./tabs";

const FILTERS: [RunStatus | null, string][] = [
  [null, "All"],
  ["COMPLETED", "Answered"],
  ["BLOCKED", "Blocked"],
  ["FAILED", "Failed"],
];
const LIMIT = 100;

export function Traces() {
  const { me } = useSession();
  const given = useSearchParams().get("status");
  const status = FILTERS.find(([key]) => key === given)?.[0] ?? null;
  const everyone = me.permissions.includes("view_all_runs");
  const runs = useApi<{ runs: RunRow[]; unreadable: number }>(`/api/v1/runs?limit=${LIMIT}${status ? `&status=${status}` : ""}`);
  return (
    <div className="grid gap-6">
      <header>
        <h1 className="text-xl">{everyone ? `Questions asked at ${me.tenant_name}` : `Questions asked by ${me.display_name}`}</h1>
        <Tabs
          label="Outcome"
          items={FILTERS.map(([key, name]) => ({ href: key ? `/traces?status=${key}` : "/traces", name, here: key === status }))}
        />
      </header>
      <div className="grid gap-x-10 gap-y-10 xl:grid-cols-[minmax(0,1fr)_19rem]">
        <div className="min-w-0">
          {runs.error ? (
            <Failure what="The runs did not load" error={runs.error} retry={runs.reload} />
          ) : !runs.data ? (
            <Loading what="the runs" rows={10} />
          ) : (
            <>
              {runs.data.runs.length === 0 ? (
                <Empty>
                  {status ? "No run ended like this." : "Nothing was asked yet."}{" "}
                  <Link href="/copilot" className="link">
                    Ask a question
                  </Link>
                </Empty>
              ) : (
                <Runs runs={runs.data.runs} everyone={everyone} />
              )}
              {runs.data.runs.length === LIMIT && <p className="mt-3 text-soft">These are the newest {LIMIT}.</p>}
              {runs.data.unreadable > 0 && (
                <p className="mt-3">
                  <Marked icon={<Warning />} tone="text-warn">
                    {plural(runs.data.unreadable, "record")} can no longer be read
                  </Marked>
                </p>
              )}
            </>
          )}
        </div>
        <aside className="grid content-start gap-8">
          {everyone && <Records />}
          <PacketCheckForm />
        </aside>
      </div>
    </div>
  );
}

function ended({ stop_code: code, status }: RunRow): string {
  if (code === "not_answerable") return "No table of this role has it";
  if (code) return words(code);
  return status === "COMPLETED" ? "A result as a table" : "";
}

function Runs({ runs, everyone }: { runs: RunRow[]; everyone: boolean }) {
  const name = useNames();
  return (
    <table className="grid-table block md:table">
      <thead className="sticky top-12 bg-page max-md:hidden">
        <tr>
          <th scope="col">Asked</th>
          <th scope="col">Question</th>
          {everyone && <th scope="col">Person</th>}
          <th scope="col">Outcome</th>
          <th scope="col" className="num">
            Repairs
          </th>
          <th scope="col" className="num">
            Time
          </th>
          <th scope="col" className="num">
            Cost
          </th>
        </tr>
      </thead>
      <tbody className="max-md:block">
        {runs.map((run) => (
          <tr key={run.id} className="hover:bg-wash max-md:flex max-md:flex-wrap max-md:gap-x-4 max-md:border-b max-md:border-line max-md:py-3 max-md:*:border-0 max-md:*:p-0">
            <td className="whitespace-nowrap text-soft">{moment(run.created_at)}</td>
            <td className="w-full max-md:order-first md:max-w-0">
              <Link href={`/traces/${run.id}`} className="block min-h-6 truncate font-semibold hover:underline">
                {run.question}
              </Link>
              <span className="block truncate text-soft">{run.headline ?? ended(run)}</span>
            </td>
            {everyone && <td className="whitespace-nowrap">{name(run.user_id)}</td>}
            <td>
              <Outcome status={run.status} code={run.stop_code} />
            </td>
            <td className="num max-md:hidden">{run.attempts > 1 ? run.attempts - 1 : ""}</td>
            <td className="num">{duration(run.latency_ms)}</td>
            <td className="num max-md:hidden">{money(run.cost_usd)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Findings by name, or one line that says all is well and what was looked at. */
export function Seals({ of }: { of: SealReport }) {
  const kinds: Record<string, string> = { runs: "run", steps: "step", verified_queries: "approved query", audit_events: "trail entry" };
  const many: Record<string, string> = { verified_queries: "approved queries", audit_events: "trail entries" };
  const checked = Object.entries(of.checked).filter(([, count]) => count > 0);
  return (
    <div>
      {of.status === "intact" ? (
        <Marked icon={<Check />} tone="font-semibold text-good">
          Every seal is intact
        </Marked>
      ) : (
        <Marked icon={<Barred />} tone="font-semibold text-bad">
          {plural(of.findings.length, "record")} changed after the fact
        </Marked>
      )}
      <p className="mt-1 text-soft">
        Checked just now: {list(checked.map(([kind, count]) => plural(count, kinds[kind] ?? kind, many[kind])))}, with key{" "}
        <span className="font-mono text-sm">{of.key_id}</span>.
      </p>
      {of.findings.length > 0 && (
        <ul className="mt-2 border-t border-line">
          {of.findings.map((finding) => (
            <li key={finding.id + finding.problem} className="border-b border-line py-2">
              <span className="block wrap-anywhere">{finding.message}</span>
              <span className="block font-mono text-sm wrap-anywhere text-soft">{finding.id}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Records() {
  const audit = useApi<Audit>("/api/v1/audit?limit=1");
  return (
    <section>
      <h2 className="mb-2">Audit trail</h2>
      {audit.error ? (
        <Failure what="The seals were not checked" error={audit.error} retry={audit.reload} />
      ) : !audit.data ? (
        <Loading what="the seals" rows={3} />
      ) : (
        <>
          <Seals of={audit.data.seals} />
          <button type="button" className="button mt-3" onClick={audit.reload} disabled={audit.loading}>
            Check again
          </button>
        </>
      )}
    </section>
  );
}

/** Somebody hands over an exported packet: is it still what the service wrote? */
export function PacketCheckForm() {
  const { token } = useSession();
  const [found, setFound] = useState<{ file: string; check?: PacketCheck; problem?: string } | null>(null);
  const check = async (file: File | undefined) => {
    if (!file) return;
    try {
      const packet: unknown = JSON.parse(await file.text());
      setFound({ file: file.name, check: await call<PacketCheck>(token, "/api/v1/audit-packets/verify", { method: "POST", body: packet }) });
    } catch (reason) {
      const problem = reason instanceof ApiError ? reason.message : "This file is not a packet in JSON.";
      setFound({ file: file.name, problem });
    }
  };
  return (
    <section>
      <h2>
        <label htmlFor="packet">Check an audit packet</label>
      </h2>
      <p className="mt-1 text-soft">The JSON file that somebody exported from a run.</p>
      <input
        id="packet"
        type="file"
        accept="application/json,.json"
        className="mt-2 block w-full text-sm text-soft file:me-3 file:min-h-8 file:cursor-pointer file:rounded file:border file:border-solid file:border-edge file:bg-page file:px-3 file:font-semibold file:text-ink hover:file:bg-wash"
        onChange={(event) => check(event.target.files?.[0])}
      />
      <div aria-live="polite">
        {found && (
          <div className="mt-3">
            <Marked
              icon={found.check?.genuine ? <Check /> : <Barred />}
              tone={`font-semibold ${found.check?.genuine ? (found.check.trail === "rolled_back" ? "text-warn" : "text-good") : "text-bad"}`}
            >
              {found.check?.genuine ? "Genuine" : found.check ? "Not genuine" : "Not checked"}
            </Marked>
            <p className="mt-1">{found.check?.message ?? found.problem}</p>
            <Facts of={[["File", found.file]]} />
          </div>
        )}
      </div>
    </section>
  );
}
