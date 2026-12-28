"use client";

import Link from "next/link";
import { useRef, useState, type FormEvent } from "react";

import { call } from "@/lib/api";
import { moment } from "@/lib/format";
import type { Run, VerifiedQuery } from "@/lib/types";
import { useApi } from "@/lib/use-api";
import { useNames, useSession } from "./session";

/** A query that a lead approves answers the same question from then on, without a model. */
export function Approval({ run }: { run: Run }) {
  const { me, token } = useSession();
  const mayApprove = me.permissions.includes("approve_verified_queries");
  const approvals = useApi<{ verified_queries: VerifiedQuery[] }>("/api/v1/verified-queries");
  const dialog = useRef<HTMLDialogElement>(null);
  const [sql, setSql] = useState(run.generated_sql ?? "");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const name = useNames();

  const found = approvals.data?.verified_queries.find((item) =>
    run.verified_query_id ? item.id === run.verified_query_id : item.source_run_id === run.id && item.status === "active",
  );
  if (found)
    return (
      <p>
        {run.verified_query_id ? "Answered with the query that " : "This query was approved for reuse. "}
        {run.verified_query_id
          ? `${name(found.approved_by)} approved on ${moment(found.approved_at)}. No model was asked.`
          : `By ${name(found.approved_by)}, ${moment(found.approved_at)}.`}{" "}
        <Link href={`/catalog?view=queries#${found.id}`} className="link">
          Approved queries
        </Link>
      </p>
    );
  if (run.verified_query_id) return <p>Answered with an approved query. No model was asked.</p>;
  if (!mayApprove || run.status !== "COMPLETED" || run.revealed || !run.generated_sql || approvals.loading) return null;

  const approve = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    try {
      const edited = sql.trim() !== run.generated_sql!.trim();
      await call(token, "/api/v1/verified-queries", {
        method: "POST",
        body: { run_id: run.id, note, ...(edited ? { sql } : {}) },
      });
      dialog.current?.close();
      approvals.reload();
    } catch (reason) {
      setProblem(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <button type="button" className="button" onClick={() => dialog.current?.showModal()}>
        Approve for reuse
      </button>
      <dialog
        ref={dialog}
        aria-labelledby="approve-title"
        className="w-[44rem] max-w-[calc(100vw-2rem)] rounded border border-line bg-raised p-5 shadow-(--shadow) backdrop:bg-black/40"
      >
        <form onSubmit={approve} className="grid gap-4">
          <div>
            <h2 id="approve-title" className="text-xl">
              Approve for reuse
            </h2>
            <p className="mt-1">
              Whoever asks &ldquo;{run.question}&rdquo; gets this SQL from now on. The guard still adds the rules of the person who asks, and the
              approval ends when a definition behind it changes.
            </p>
          </div>
          <label className="grid gap-1">
            <span className="font-semibold">SQL</span>
            <textarea
              className="field max-h-[45vh] min-h-48 font-mono text-xs leading-5"
              rows={14}
              spellCheck={false}
              value={sql}
              onChange={(event) => setSql(event.target.value)}
            />
          </label>
          <label className="grid gap-1">
            <span className="font-semibold">Why it is right</span>
            <input className="field" value={note} maxLength={1000} onChange={(event) => setNote(event.target.value)} />
          </label>
          {problem && (
            <p role="alert" className="text-bad">
              {problem}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <button type="button" className="button" onClick={() => dialog.current?.close()}>
              Cancel
            </button>
            <button type="submit" className="button button-main" disabled={busy}>
              Approve the query
            </button>
          </div>
        </form>
      </dialog>
    </div>
  );
}
