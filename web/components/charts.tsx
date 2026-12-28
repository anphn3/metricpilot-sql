"use client";

import { useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode, type RefObject } from "react";

import { axis, spread } from "@/lib/scale";
import { compact, number } from "@/lib/format";
import type { Unit } from "@/lib/types";

export interface Mark {
  name: string;
  value: number | null; // null: withheld or missing, `shown` says which
  shown: string;
  strong?: boolean; // the ones the headline is about
  also?: string; // a second value for the tooltip
}

export function useWidth(of: RefObject<HTMLElement | null>, first = 520): number {
  const [width, setWidth] = useState(first);
  useLayoutEffect(() => {
    const box = of.current;
    if (!box) return;
    const measure = () => setWidth(box.clientWidth);
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(box);
    return () => watch.disconnect();
  }, [of]);
  return width;
}

function Bubble({ x, width, children }: { x: number; width: number; children: ReactNode }) {
  const left = x < width / 2;
  return (
    <div
      role="status"
      className="pointer-events-none absolute top-0 z-10 rounded border border-line bg-raised px-2 py-1 text-sm whitespace-nowrap shadow-(--shadow)"
      style={left ? { insetInlineStart: x + 12 } : { insetInlineEnd: width - x + 12 }}
    >
      {children}
    </div>
  );
}

// -- one number per name ----------------------------------------------------------------------------------------------

/** A name, a bar and its number on one line. Every number is printed, so there is nothing to hover for. */
export function Bars({ marks, label }: { marks: Mark[]; label: string }) {
  const values = marks.flatMap((mark) => (mark.value === null ? [] : [mark.value]));
  const low = Math.min(0, ...values);
  const size = Math.max(0, ...values) - low || 1;
  const widest = Math.max(...marks.map((mark) => mark.shown.length));
  const track = `(100% - ${widest + 1}ch)`;
  return (
    <ul aria-label={label} className="grid grid-cols-[fit-content(45%)_minmax(0,1fr)] gap-x-3 text-sm tabular-nums">
      {marks.map((mark) => {
        const from = (Math.min(0, mark.value ?? 0) - low) / size;
        const long = Math.abs(mark.value ?? 0) / size;
        return (
          <li key={mark.name} className="col-span-2 grid min-h-7 grid-cols-subgrid items-center">
            <span className={mark.strong ? "" : "text-soft"}>{mark.name}</span>
            <span className="flex items-center gap-2" style={{ paddingInlineStart: `calc(${track} * ${from})` }}>
              {mark.value !== null && (
                <span
                  aria-hidden="true"
                  className={`h-3 shrink-0 ${mark.strong ? "bg-ink" : "bg-rest"} ${mark.value < 0 ? "rounded-s" : "rounded-e"}`}
                  style={{ width: `max(2px, calc(${track} * ${long}))` }}
                />
              )}
              <span className={mark.strong ? "font-semibold" : mark.value === null ? "text-soft" : ""}>{mark.shown}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}

// -- one number per pair of names ---------------------------------------------------------------------------------------

/** One small bar chart per series on a shared scale. Position tells the series apart, so no colors are needed. */
export function BarPanels({
  rows,
  series,
  at,
  unit,
  label,
}: {
  rows: string[];
  series: string[];
  at: (row: string, series: string) => Mark | null;
  unit: Unit | null;
  label: string;
}) {
  const [over, setOver] = useState<string | null>(null);
  const all = rows.flatMap((row) => series.map((one) => at(row, one)?.value ?? 0));
  const ticks = axis(all, { zero: true, count: 2 });
  const size = ticks.at(-1)! - ticks[0]!;
  return (
    <div role="group" aria-label={label} className="overflow-x-auto">
      {/* every panel as wide as the next one: only then does the same length mean the same number */}
      <table className="w-full min-w-96 table-fixed border-collapse text-sm tabular-nums">
        <colgroup>
          <col className="w-[28%]" />
        </colgroup>
        <thead>
          <tr>
            <td />
            {series.map((one) => (
              <th key={one} scope="col" className="ps-1.5 pe-4 pb-2 text-start align-bottom leading-4">
                {one}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row}>
              <th scope="row" className="py-0 pe-3 text-start font-normal text-soft">
                {row}
              </th>
              {series.map((one) => {
                const mark = at(row, one);
                const key = `${row}/${one}`;
                return (
                  <td
                    key={one}
                    tabIndex={0}
                    className="relative h-7 ps-1.5 pe-4"
                    onPointerEnter={() => setOver(key)}
                    onPointerLeave={() => setOver(null)}
                    onFocus={() => setOver(key)}
                    onBlur={() => setOver(null)}
                  >
                    <span className="sr-only">{mark?.shown ?? "no value"}</span>
                    <span aria-hidden="true" className="flex h-7 items-center border-s border-edge">
                      {mark?.value != null ? (
                        <span
                          className={`h-3 rounded-e ${mark.strong || over === key ? "bg-ink" : "bg-rest"}`}
                          style={{ width: `${(100 * Math.abs(mark.value)) / size}%`, minWidth: 2 }}
                        />
                      ) : (
                        <span className="ps-1 text-xs text-soft">{mark ? "withheld" : "none"}</span>
                      )}
                    </span>
                    {over === key && mark && (
                      <span
                        aria-hidden="true"
                        className="pointer-events-none absolute start-1.5 bottom-full z-10 rounded border border-line bg-raised px-2 py-1 whitespace-nowrap shadow-(--shadow)"
                      >
                        <b className="font-semibold">{mark.shown}</b>{" "}
                        <span className="text-soft">
                          {row}, {one}
                        </span>
                      </span>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
        <tfoot aria-hidden="true">
          <tr className="text-xs text-soft">
            <td />
            {series.map((one) => (
              <td key={one} className="ps-1.5 pe-4 pt-1">
                <span className="flex justify-between">
                  <span>{compact(ticks[0]!, unit)}</span>
                  <span>{compact(ticks.at(-1)!, unit)}</span>
                </span>
              </td>
            ))}
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

// -- over time ------------------------------------------------------------------------------------------------------------

const AXIS = 24;

export function Line({
  marks,
  unit,
  label,
  height = 240,
  context = [],
  contextStroke = "var(--line)",
  ticks: given,
  quiet = false,
}: {
  marks: Mark[];
  unit: Unit | null;
  label: string;
  height?: number;
  context?: (number | null)[][]; // other series for comparison, in the background
  contextStroke?: string;
  ticks?: number[];
  quiet?: boolean; // a small panel: only the first and the last period
}) {
  const box = useRef<HTMLDivElement>(null);
  const width = useWidth(box);
  const [at, setAt] = useState<number | null>(null);

  const values = [...marks.map((mark) => mark.value), ...context.flat()].filter((value) => value !== null);
  const ticks = given ?? axis(values, { zero: false });
  const [low, high] = [ticks[0]!, ticks.at(-1)!];
  const last = marks.findLastIndex((mark) => mark.value !== null);
  const start = Math.max(...ticks.map((tick) => compact(tick, unit).length)) * 7 + 8;
  const end = quiet ? 8 : (marks[last]?.shown.length ?? 0) * 7 + 14;
  const plot = Math.max(width - start - end, 40);
  const floor = height - AXIS;
  const x = (index: number) => start + (marks.length === 1 ? plot / 2 : (index * plot) / (marks.length - 1));
  const y = (value: number) => 8 + (1 - (value - low) / (high - low)) * (floor - 8);
  const path = (points: (number | null)[]) =>
    points.map((value, index) => (value === null ? "" : `${index && points[index - 1] !== null ? "L" : "M"}${x(index)} ${y(value)}`)).join("");
  const named = quiet ? [0, marks.length - 1] : spread(marks.length, plot, 62);

  const near = (event: PointerEvent<HTMLElement>) => {
    const inside = event.clientX - event.currentTarget.getBoundingClientRect().left - start;
    setAt(Math.min(marks.length - 1, Math.max(0, Math.round((inside / plot) * (marks.length - 1)))));
  };
  const step = (event: KeyboardEvent) => {
    const by = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!by) return;
    event.preventDefault();
    setAt((now) => Math.min(marks.length - 1, Math.max(0, (now ?? last) + by)));
  };

  return (
    <div
      ref={box}
      role="group"
      aria-label={`${label}. Arrow keys read single values.`}
      tabIndex={0}
      className="relative"
      onPointerMove={near}
      onPointerLeave={() => setAt(null)}
      onFocus={(event) => event.currentTarget.matches(":focus-visible") && setAt(last)}
      onBlur={() => setAt(null)}
      onKeyDown={step}
    >
      <svg aria-hidden="true" width={width} height={height} className="block text-xs tabular-nums">
        {ticks.map((tick) => (
          <g key={tick}>
            <line x1={start} x2={start + plot} y1={y(tick)} y2={y(tick)} stroke={tick === 0 ? "var(--edge)" : "var(--line)"} />
            {(!quiet || tick === low || tick === high) && (
              <text x={start - 8} y={y(tick)} dy="0.35em" textAnchor="end" fill="var(--soft)">
                {compact(tick, unit)}
              </text>
            )}
          </g>
        ))}
        {named.map((index) => (
          <text
            key={index}
            x={x(index)}
            y={height - 6}
            textAnchor={quiet ? (index ? "end" : "start") : "middle"}
            fill="var(--soft)"
          >
            {marks[index]?.name}
          </text>
        ))}
        {context.map((points, index) => (
          <path key={index} d={path(points)} fill="none" stroke={contextStroke} strokeWidth="1.5" />
        ))}
        <path
          d={path(marks.map((mark) => mark.value))}
          fill="none"
          stroke="var(--ink)"
          strokeWidth="2"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        {at !== null && <line x1={x(at)} x2={x(at)} y1={8} y2={floor} stroke="var(--edge)" />}
        {[last, at].map(
          (index, key) =>
            index !== null &&
            marks[index]?.value != null && (
              <circle key={key} cx={x(index)} cy={y(marks[index].value)} r="4" fill="var(--ink)" stroke="var(--page)" strokeWidth="2" />
            ),
        )}
        {!quiet && marks[last]?.value != null && (
          <text x={x(last) + 10} y={y(marks[last].value)} dy="0.35em" fontWeight="600" fill="var(--ink)">
            {marks[last].shown}
          </text>
        )}
      </svg>
      {at !== null && marks[at] && (
        <Bubble x={x(at)} width={width}>
          <b className="font-semibold">{marks[at].shown}</b> <span className="text-soft">{marks[at].name}</span>
          {marks[at].also && <span className="block text-soft">{marks[at].also}</span>}
        </Bubble>
      )}
    </div>
  );
}

/** Several developments: each in its own small panel, with the others in light gray behind it. */
export function LinePanels({ panels, unit }: { panels: { name: string; marks: Mark[] }[]; unit: Unit | null }) {
  const values = panels.flatMap((panel) => panel.marks.flatMap((mark) => (mark.value === null ? [] : [mark.value])));
  const ticks = axis(values, { zero: false, count: 3 });
  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(15rem,1fr))] gap-x-6 gap-y-4">
      {panels.map((panel) => (
        <figure key={panel.name}>
          <figcaption className="flex justify-between text-sm">
            <span className="font-semibold">{panel.name}</span>
            <span className="tabular-nums">{panel.marks.findLast((mark) => mark.value !== null)?.shown}</span>
          </figcaption>
          <Line
            marks={panel.marks}
            unit={unit}
            label={panel.name}
            height={128}
            ticks={ticks}
            quiet
            context={panels.filter((other) => other !== panel).map((other) => other.marks.map((mark) => mark.value))}
          />
        </figure>
      ))}
    </div>
  );
}

// -- before and after --------------------------------------------------------------------------------------------------------

export interface Pair {
  name: string;
  before: number | null;
  after: number | null;
  shown: string; // the difference in words
}

/** Where a number was, where it goes, and by how much. */
export function Moves({ pairs, unit, label }: { pairs: Pair[]; unit: Unit | null; label: string }) {
  const values = pairs.flatMap((pair) => [pair.before, pair.after]).filter((value) => value !== null);
  if (values.length === 0) return null;
  const ticks = axis(values, { zero: true });
  const share = (value: number) => (100 * (value - ticks[0]!)) / (ticks.at(-1)! - ticks[0]!);
  return (
    <figure>
      <figcaption className="mb-2 flex flex-wrap gap-x-4 text-sm text-soft">
        <Key>as defined now</Key>
        <Key full>with the change</Key>
      </figcaption>
      <ul aria-label={label} className="grid grid-cols-[fit-content(40%)_minmax(0,1fr)_max-content] gap-x-4 text-sm tabular-nums">
        {pairs.map(({ name, before, after, shown }) => (
          <li key={name} className="col-span-3 grid min-h-8 grid-cols-subgrid items-center border-b border-line">
            <span>{name}</span>
            <svg aria-hidden="true" className="h-8 w-full overflow-visible px-1.5">
              {before !== null && after !== null && (
                <line x1={`${share(before)}%`} x2={`${share(after)}%`} y1="50%" y2="50%" stroke="var(--rest)" strokeWidth="2" />
              )}
              {before !== null && <Point at={share(before)} />}
              {after !== null && <Point at={share(after)} full />}
            </svg>
            <span className="text-end">
              <span className="sr-only">
                {before === null ? "no value" : number(before, unit)} now, {after === null ? "no value" : number(after, unit)} with the change,{" "}
              </span>
              {shown}
            </span>
          </li>
        ))}
        <li aria-hidden="true" className="col-span-3 grid grid-cols-subgrid pt-1 text-xs text-soft">
          <span />
          <span className="relative mx-1.5 h-4">
            {ticks.map((tick, at) => (
              <span
                key={tick}
                className={`absolute -translate-x-1/2 ${at % 2 ? "max-sm:hidden" : ""}`}
                style={{ insetInlineStart: `${share(tick)}%` }}
              >
                {compact(tick, unit)}
              </span>
            ))}
          </span>
          <span />
        </li>
      </ul>
    </figure>
  );
}

/** Hollow for what is, full for what would be. The ring in the color of the page keeps two of them apart. */
function Point({ at, full = false }: { at: number; full?: boolean }) {
  return (
    <>
      <circle cx={`${at}%`} cy="50%" r="7" fill="var(--page)" />
      {full ? (
        <circle cx={`${at}%`} cy="50%" r="5" fill="var(--ink)" />
      ) : (
        <circle cx={`${at}%`} cy="50%" r="4" fill="none" stroke="var(--rest)" strokeWidth="2" />
      )}
    </>
  );
}

function Key({ full, children }: { full?: boolean; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <svg aria-hidden="true" width="12" height="12">
        <Point at={50} full={full} />
      </svg>
      {children}
    </span>
  );
}

// -- shares with their uncertainty ------------------------------------------------------------------------------------------------

export interface Estimate {
  name: string;
  value: number; // all three between 0 and 1
  low: number;
  high: number;
  shown: string;
  strong?: boolean;
}

/** A point where the share was measured and a line over the range it may really lie in. */
export function Intervals({ rows, label }: { rows: Estimate[]; label: string }) {
  return (
    <ul aria-label={label} className="grid grid-cols-[max-content_minmax(0,1fr)_max-content] gap-x-4 tabular-nums">
      {rows.map(({ name, value, low, high, shown, strong }) => (
        <li key={name} className="col-span-3 grid min-h-9 grid-cols-subgrid items-center border-b border-line">
          <span className={strong ? "font-semibold" : ""}>{name}</span>
          <svg aria-hidden="true" className={`h-9 w-full overflow-visible px-1.5 ${strong ? "text-ink" : "text-rest"}`} fill="currentColor">
            <line x1={`${low * 100}%`} x2={`${high * 100}%`} y1="50%" y2="50%" stroke="currentColor" strokeWidth="2" />
            <circle cx={`${value * 100}%`} cy="50%" r="7" stroke="var(--page)" strokeWidth="2" />
          </svg>
          <span className={`text-end ${strong ? "font-semibold" : ""}`}>{shown}</span>
        </li>
      ))}
      <li aria-hidden="true" className="col-span-3 grid grid-cols-subgrid pt-1 text-xs text-soft">
        <span />
        <span className="relative mx-1.5 h-4">
          {[0, 25, 50, 75, 100].map((tick) => (
            <span key={tick} className="absolute -translate-x-1/2" style={{ insetInlineStart: `${tick}%` }}>
              {tick}%
            </span>
          ))}
        </span>
        <span />
      </li>
    </ul>
  );
}

export interface Spot {
  name: string;
  x: number;
  y: number; // between 0 and 1
  shown: string;
  strong?: boolean;
  before?: boolean; // the label stands before the point instead of after it
}

/** What more time buys. Every step on the time axis is ten times the one before. */
export function Tradeoff({ spots, label, height = 248 }: { spots: Spot[]; label: string; height?: number }) {
  const box = useRef<HTMLDivElement>(null);
  const width = useWidth(box);
  const powers = [Math.floor(Math.log10(Math.min(...spots.map((spot) => spot.x)))), Math.ceil(Math.log10(Math.max(...spots.map((spot) => spot.x))))] as const;
  const [start, floor] = [40, height - 40];
  const x = (value: number) => start + ((Math.log10(value) - powers[0]) / (powers[1] - powers[0])) * (width - start - 16);
  const y = (value: number) => 8 + (1 - value) * (floor - 8);
  const ticks = Array.from({ length: powers[1] - powers[0] + 1 }, (_, at) => 10 ** (powers[0] + at));
  return (
    <div ref={box}>
      <svg role="img" aria-label={label} width={width} height={height} className="block text-xs tabular-nums">
        {[0, 0.25, 0.5, 0.75, 1].map((tick) => (
          <g key={tick}>
            <line x1={start} x2={width - 16} y1={y(tick)} y2={y(tick)} stroke={tick === 0 ? "var(--edge)" : "var(--line)"} />
            <text x={start - 8} y={y(tick)} dy="0.35em" textAnchor="end" fill="var(--soft)">
              {tick * 100}%
            </text>
          </g>
        ))}
        {ticks.map((tick, at) => (
          <text key={tick} x={x(tick)} y={floor + 16} textAnchor={at === 0 ? "start" : at === ticks.length - 1 ? "end" : "middle"} fill="var(--soft)">
            {Number(tick.toPrecision(1))} ms
          </text>
        ))}
        <text x={start} y={height - 6} fill="var(--soft)">
          Time for one search, median, each step ten times longer
        </text>
        {spots.map((spot) => (
          <g key={spot.name} textAnchor={spot.before ? "end" : "start"}>
            <circle cx={x(spot.x)} cy={y(spot.y)} r="5" fill={spot.strong ? "var(--ink)" : "var(--rest)"} stroke="var(--page)" strokeWidth="2" />
            <text className="halo" fill={spot.strong ? "var(--ink)" : "var(--soft)"}>
              <tspan x={x(spot.x) + (spot.before ? -10 : 10)} y={y(spot.y) - 2} fontWeight={spot.strong ? 600 : 400}>
                {spot.name}
              </tspan>
              <tspan x={x(spot.x) + (spot.before ? -10 : 10)} y={y(spot.y) + 12}>
                {spot.shown}
              </tspan>
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}
