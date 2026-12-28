import type { Step } from "./types.ts";

export interface Bar {
  step: Step;
  start: number; // both as a share of the whole run
  size: number;
}

/** Steps on the time axis of their run. What happened between two steps belongs to nobody and stays empty. */
export function bars(steps: Step[], total: number): { bars: Bar[]; end: number } {
  const end = Math.max(total, ...steps.map((step) => step.offset_ms + step.latency_ms), 1);
  return { end, bars: steps.map((step) => ({ step, start: step.offset_ms / end, size: step.latency_ms / end })) };
}

/** Each repair with the query before it, what was wrong, and the query after it. */
export function repairs(steps: Step[]): { at: number; before: string; problems: string[]; after: string | null }[] {
  return steps.flatMap((step, index) => {
    if (step.state !== "SELF_HEAL" || !step.detail) return [];
    const next = steps.slice(index + 1).find((later) => later.state === "PLAN_SQL")?.detail;
    return [
      {
        at: step.seq,
        before: String(step.detail.sql ?? ""),
        problems: (step.detail.problems as string[] | undefined) ?? [],
        after: typeof next?.sql === "string" && next.sql ? next.sql : null,
      },
    ];
  });
}
