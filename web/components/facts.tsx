import type { ReactNode } from "react";

/** Names and values, one pair a line. Pairs without a value are left out. */
export function Facts({ of }: { of: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4">
      {of
        .filter(([, value]) => value !== null && value !== undefined && value !== false && value !== "")
        .map(([name, value]) => (
          <div key={name} className="col-span-2 grid grid-cols-subgrid border-b border-line py-2">
            <dt className="text-soft">{name}</dt>
            <dd className="min-w-0 wrap-break-word tabular-nums">{value}</dd>
          </div>
        ))}
    </dl>
  );
}
