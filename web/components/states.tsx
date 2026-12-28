"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import type { ApiError } from "@/lib/api";
import type { RunStatus } from "@/lib/types";
import { Barred, Check, Marked, Warning } from "./icons";

/** A failed load says so. It never looks like a list with nothing in it. */
export function Failure({ what, error, retry }: { what: string; error: ApiError; retry?: () => void }) {
  return (
    <div role="alert" className="max-w-prose py-6">
      <p className="flex items-center gap-2 font-semibold text-bad">
        <Warning />
        {what}
      </p>
      <p className="mt-1">{error.message}</p>
      {error.code === "unreachable" && (
        <p className="mt-1 text-soft">
          Start it with <code className="font-mono text-sm text-ink">make api</code> or{" "}
          <code className="font-mono text-sm text-ink">docker compose up</code>.
        </p>
      )}
      {error.code === "interrupted" && (
        <p className="mt-1 text-soft">
          The service finishes the question without this page. Its answer will be the newest of{" "}
          <Link href="/traces" className="link text-ink">
            your runs
          </Link>
          .
        </p>
      )}
      {retry && (
        <button type="button" className="button mt-3" onClick={retry}>
          Load again
        </button>
      )}
    </div>
  );
}

export function Loading({ what, rows = 6 }: { what: string; rows?: number }) {
  return (
    <div role="status" className="late py-2">
      <span className="sr-only">Loading {what}</span>
      <div aria-hidden="true" className="grid gap-3">
        {Array.from({ length: rows }, (_, at) => (
          <div key={at} className="h-4 rounded bg-wash" style={{ width: `${[92, 78, 85, 64, 88, 71][at % 6]}%` }} />
        ))}
      </div>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="max-w-prose py-6 text-soft">{children}</p>;
}

/** Color only where somebody may have to act: an answer that came is plain text. */
export function Outcome({ status, code }: { status: RunStatus; code?: string | null }) {
  if (status === "COMPLETED")
    return (
      <Marked icon={<Check />}>Answered</Marked>
    );
  if (status === "RUNNING") return <span className="whitespace-nowrap text-soft">Still running</span>;
  if (code === "not_answerable")
    return (
      <Marked icon={<Barred />}>Not answered</Marked>
    );
  return (
    <Marked icon={status === "BLOCKED" ? <Barred /> : <Warning />} tone={status === "BLOCKED" ? "text-bad" : "text-warn"}>
      {status === "BLOCKED" ? "Blocked" : "Failed"}
    </Marked>
  );
}
