"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { hunks } from "@/lib/diff";
import type { Annotated, Note } from "@/lib/notes";
import type { DiffLine } from "@/lib/types";
import { plural } from "@/lib/format";

const APART = 10; // px between two notes

/** A long line goes on below itself, a step further in than it starts. */
const inwards = (text: string) => ({ "--in": text.search(/\S|$/) + 4 }) as React.CSSProperties;

/** SQL with the reason for a line in the margin beside it. Where there is no margin, the notes follow the SQL. */
export function SqlView({ of, label }: { of: Annotated; label: string }) {
  const code = useRef<HTMLElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const [tops, setTops] = useState<number[]>([]);
  const [end, setEnd] = useState(0);
  const [lit, setLit] = useState<Note | null>(null);

  // A note stands at its line, or as close below it as the note before leaves room for.
  useLayoutEffect(() => {
    const [notes, lines] = [list.current, code.current?.children];
    if (!notes || !lines) return;
    const place = () => {
      let free = 0;
      const start = (lines[0] as HTMLElement).offsetTop;
      const found = [...notes.children].map((item, at) => {
        const top = Math.max(free, (lines[of.notes[at]!.lines[0]! - 1] as HTMLElement).offsetTop - start);
        free = top + (item as HTMLElement).offsetHeight + APART;
        return top;
      });
      setTops(found);
      setEnd(free);
    };
    place();
    const watch = new ResizeObserver(place);
    watch.observe(notes);
    watch.observe(code.current!);
    return () => watch.disconnect();
  }, [of]);

  return (
    <div className="sql">
      <div className="sql-body" style={{ "--notes": `${end}px` } as React.CSSProperties}>
        <pre className="sql-code" role="region" aria-label={label}>
          <code ref={code}>
            {of.lines.map((line, at) => (
              <span
                key={at}
                className="sql-line"
                data-line={at + 1}
                data-mark={line.mark ?? undefined}
                data-lit={lit?.lines.includes(at + 1) || undefined}
              >
                <span className="sql-text" style={inwards(line.text)}>{`${line.text}\n`}</span>
              </span>
            ))}
          </code>
        </pre>
        {of.notes.length > 0 && (
          <ol ref={list} className="sql-notes" aria-label="Notes on the SQL">
            {of.notes.map((note, at) => (
              <li
                key={at}
                className="sql-note"
                data-kind={note.kind}
                style={{ "--top": `${tops[at] ?? 0}px` } as React.CSSProperties}
                onPointerEnter={() => setLit(note)}
                onPointerLeave={() => setLit(null)}
              >
                <b>
                  <span className="sr-only">{note.lines.length > 1 ? "Lines " : "Line "}</span>
                  {note.lines.slice(0, 5).join(", ")}
                  {note.lines.length > 5 && ` and ${note.lines.length - 5} more`}
                </b>{" "}
                <Ticked text={note.texts.join(" ")} />
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}

export function DiffView({ lines, label, around = 3 }: { lines: DiffLine[]; label: string; around?: number }) {
  const { parts, rest } = hunks(lines, around);
  return (
    <pre className="sql-code" role="region" aria-label={label}>
      <code>
        {parts.map((part, at) => (
          <span key={at} className="block">
            <Skipped count={part.skipped} />
            {part.lines.map((line, row) => (
              <span key={row} className="diff-line" data-op={line.op}>
                <span aria-hidden="true">{line.before}</span>
                <span aria-hidden="true">{line.after}</span>
                <span>{line.op === "added" ? "+" : line.op === "removed" ? "-" : " "}</span>
                <span className="sql-text" style={inwards(line.text)}>{`${line.text}\n`}</span>
              </span>
            ))}
          </span>
        ))}
        <Skipped count={rest} />
      </code>
    </pre>
  );
}

function Skipped({ count }: { count: number }) {
  if (count === 0) return null;
  return <span className="block border-y border-line py-0.5 ps-20 font-sans text-faint">{plural(count, "unchanged line")}</span>;
}

/** The service puts code in a sentence between backticks. */
export function Ticked({ text }: { text: string }) {
  return text.split("`").map((part, at) =>
    at % 2 ? (
      <code key={at} className="font-mono text-[0.93em]">
        {part}
      </code>
    ) : (
      part
    ),
  );
}

/** What the three grades of a line mean. Only the ones that occur. */
export function Legend({ of }: { of: Annotated }) {
  const marks = new Set(of.lines.map((line) => line.mark));
  const items: [boolean, ReactNode][] = [
    [marks.has("guard"), <span key="g" className="bg-wash px-1 text-ink">written by the guard</span>],
    [marks.has("rule"), <span key="r" className="text-ink">required by a definition</span>],
    [marks.has(null) && marks.size > 1, <span key="m">the model&apos;s own</span>],
  ];
  const shown = items.flatMap(([on, item]) => (on ? [item] : []));
  if (shown.length < 2) return null;
  return (
    <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-soft">
      Lines
      {shown}
    </p>
  );
}

export function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="link min-h-6 px-1 text-sm text-soft hover:text-ink"
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      }}
    >
      <span aria-live="polite">{copied ? "Copied" : "Copy SQL"}</span>
    </button>
  );
}
