"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import { ApiError, ask } from "@/lib/api";
import { duration, moment, period } from "@/lib/format";
import { STAGE, upcoming } from "@/lib/stages";
import type { Run, RunRow, StepLine } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { RunView } from "./run-view";
import { useSession } from "./session";
import { Ticked } from "./sql-view";
import { Failure, Loading, Outcome } from "./states";

const answered = new Map<string, Run>(); // Back and Forward show an answer again without asking for it

export function Ask() {
  const { token, me } = useSession();
  const router = useRouter();
  const runId = useSearchParams().get("run");
  const [asking, setAsking] = useState<{ question: string; steps: StepLine[] } | null>(null);
  const [problem, setProblem] = useState<{ what: string; error: ApiError } | null>(null);
  const kept = runId ? answered.get(`${token} ${runId}`) : undefined;
  const loaded = useApi<Run>(runId && !kept ? `/api/v1/runs/${encodeURIComponent(runId)}` : null);
  const run = kept ?? loaded.data;

  const put = async (question: string, purpose?: string) => {
    setProblem(null);
    setAsking({ question, steps: [] });
    let begun = false;
    try {
      const found = await ask(token, { question, ...(purpose ? { reveal: true, purpose } : {}) }, (step) => {
        begun = true;
        setAsking((now) => now && { ...now, steps: [...now.steps, step] });
      });
      answered.set(`${token} ${found.id}`, found);
      router.push(`/copilot?run=${found.id}`, { scroll: false });
    } catch (reason) {
      const error = reason instanceof ApiError ? reason : new ApiError(0, "unknown", String(reason));
      setProblem({ what: begun ? "The answer did not arrive" : "The question was not asked", error });
    } finally {
      setAsking(null);
    }
  };

  return (
    <div className="grid gap-6">
      <Question key={`question ${run?.id}`} first={run?.question ?? asking?.question ?? ""} busy={asking !== null} onAsk={put} />
      {problem && <Failure {...problem} />}
      {asking ? (
        <Progress steps={asking.steps} />
      ) : run ? (
        <RunView key={`answer ${run.id}`} run={run} />
      ) : loaded.error ? (
        <Failure
          what={loaded.error.status === 404 ? `${me.display_name} has no such run` : "The run did not load"}
          error={loaded.error}
          retry={loaded.error.status === 404 ? undefined : loaded.reload}
        />
      ) : runId ? (
        <Loading what="the answer" />
      ) : (
        !problem && <Start onAsk={put} />
      )}
    </div>
  );
}

function Question({ first, busy, onAsk }: { first: string; busy: boolean; onAsk: (question: string, purpose?: string) => void }) {
  const { me } = useSession();
  const [text, setText] = useState(first);
  const [open, setOpen] = useState(false);
  const [purpose, setPurpose] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const jump = (event: globalThis.KeyboardEvent) => {
      const typing = (event.target as HTMLElement).closest("input, textarea, select, dialog");
      if (event.key !== "/" || typing || event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      field.current?.select();
    };
    window.addEventListener("keydown", jump);
    return () => window.removeEventListener("keydown", jump);
  }, []);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (text.trim() && !busy && (!open || purpose.trim())) onAsk(text.trim(), open ? purpose.trim() : undefined);
  };
  const enter = (event: KeyboardEvent) => {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  };

  return (
    <form onSubmit={submit} className="grid gap-2 border-b border-line pb-6">
      <h1 className="text-xl">
        <label htmlFor="question">Ask about {me.tenant_name}</label>
      </h1>
      <div className="flex gap-2">
        <textarea
          ref={field}
          id="question"
          name="question"
          className="field field-sizing-content max-h-40 min-h-10 resize-none px-3 py-2 text-lg"
          rows={1}
          maxLength={2000}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={enter}
          aria-describedby="about-data"
        />
        <button type="submit" className="button button-main px-4" disabled={busy || !text.trim() || (open && !purpose.trim())}>
          Ask
          <kbd className="font-mono text-xs font-normal max-sm:hidden">Enter</kbd>
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-soft">
        <p id="about-data">
          The data ends on {period(me.as_of)}.{me.model.simulated && " An offline stand-in for the model writes the SQL."}
        </p>
        {me.permissions.includes("reveal_pii") && (
          <label className="flex min-h-6 items-center gap-2 text-ink">
            <input type="checkbox" checked={open} onChange={(event) => setOpen(event.target.checked)} />
            Open restricted data for this question
          </label>
        )}
        {open && (
          <label className="flex items-center gap-2 text-ink max-sm:w-full">
            Purpose, for the audit trail
            <input className="field w-72" required maxLength={500} value={purpose} onChange={(event) => setPurpose(event.target.value)} />
          </label>
        )}
        <p className="ms-auto text-sm max-lg:hidden">
          <kbd className="rounded border border-line px-1 font-mono text-xs">/</kbd> goes to the question
        </p>
      </div>
    </form>
  );
}

function Progress({ steps }: { steps: StepLine[] }) {
  return (
    <ol aria-live="polite" className="max-w-3xl">
      {steps.map((step) => (
        <li key={step.seq} className="grid grid-cols-[6rem_minmax(0,1fr)_max-content] gap-3 border-b border-line py-2">
          <span className="font-semibold">{STAGE[step.state]}</span>
          <span className={step.status === "ok" ? "" : "text-warn"}>
            <Ticked text={step.title} />
          </span>
          <span className="text-soft tabular-nums">{duration(step.latency_ms)}</span>
        </li>
      ))}
      <li className="py-2 text-soft">{upcoming(steps.at(-1))}</li>
    </ol>
  );
}

function Start({ onAsk }: { onAsk: (question: string) => void }) {
  const { me, directory } = useSession();
  const presets = directory.presets.filter((preset) => preset.tenant_id === me.tenant_id);
  const recent = useApi<{ runs: RunRow[] }>("/api/v1/runs?limit=40");
  const mine = recent.data?.runs.filter((run) => run.user_id === me.user_id).slice(0, 8) ?? [];
  const groups = [
    ["Answered", presets.filter((preset) => preset.ends === "COMPLETED")],
    ["Refused", presets.filter((preset) => preset.ends !== "COMPLETED")],
  ] as const;
  return (
    <div className="grid gap-x-10 gap-y-8 lg:grid-cols-[minmax(0,8fr)_minmax(0,5fr)]">
      <div className="grid content-start gap-x-10 gap-y-8 md:grid-cols-2">
        {groups.map(([title, items]) => (
          <section key={title}>
            <h2>{title === "Answered" ? "Questions with an answer" : "Questions that are refused"}</h2>
            <ul className="mt-2 border-t border-line">
              {items.map((preset) => (
                <li key={preset.id} className="border-b border-line">
                  <button type="button" onClick={() => onAsk(preset.question)} className="group w-full py-3 text-start hover:bg-wash">
                    <span className="block font-semibold underline-offset-3 group-hover:underline">{preset.title}</span>
                    <span className="mt-0.5 block text-soft">{preset.shows}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
      <section>
        <h2>Asked by {me.display_name}</h2>
        <div className="mt-2 border-t border-line">
          {recent.error ? (
            <Failure what="Earlier questions did not load" error={recent.error} retry={recent.reload} />
          ) : recent.loading ? (
            <Loading what="earlier questions" rows={4} />
          ) : mine.length === 0 ? (
            <p className="py-3 text-soft">No question yet.</p>
          ) : (
            <ul>
              {mine.map((run) => (
                <li key={run.id} className="border-b border-line">
                  <Link href={`/copilot?run=${run.id}`} className="group block py-3 hover:bg-wash">
                    <span className="block truncate font-semibold underline-offset-3 group-hover:underline">{run.question}</span>
                    <span className="mt-0.5 flex justify-between gap-3 text-soft">
                      <span className="truncate">{run.headline ?? <Outcome status={run.status} code={run.stop_code} />}</span>
                      <span className="whitespace-nowrap tabular-nums">{moment(run.created_at)}</span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </div>
  );
}
