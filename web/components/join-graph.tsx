"use client";

import Link from "next/link";
import { useMemo, useRef } from "react";

import { layout } from "@/lib/graph";
import { list, words } from "@/lib/format";
import type { Catalog, Join } from "@/lib/types";
import { useWidth } from "./charts";

const BOX = { width: 176, height: 44, row: 58 };

/** `a.x = b.y AND …` -> the columns, once where both sides call them the same. */
export function keys(join: Join): string {
  return list(
    join.condition.split(" AND ").map((part) => {
      const [left, right] = part.split(" = ").map((side) => side.split(".").at(-1)!.trim());
      return left === right || !right ? left! : `${left} = ${right}`;
    }),
  );
}

export function JoinGraph({ catalog, chosen }: { catalog: Catalog; chosen: string | null }) {
  const box = useRef<HTMLDivElement>(null);
  const width = useWidth(box, 1100);
  const names = new Map(catalog.tables.map((table) => [table.name, table.label]));
  const { layers, rows, at, edges } = useMemo(() => layout(catalog.tables.map((table) => table.name), catalog.joins), [catalog]);
  const x = (layer: number) => (layers === 1 ? 0 : (layer * (width - BOX.width)) / (layers - 1));
  const y = (row: number) => row * BOX.row + BOX.row / 2;

  return (
    <div ref={box}>
      <div className="relative max-md:hidden" style={{ height: rows * BOX.row }}>
        <svg aria-hidden="true" width={width} height={rows * BOX.row} className="absolute inset-0" fill="none">
          {edges.map(({ join, via }, index) => {
            const lit = join.left === chosen || join.right === chosen;
            const [from, to] = [via[0]!, via.at(-1)!];
            let path = "";
            via.slice(1).forEach((next, step) => {
              const before = via[step]!;
              const [x1, y1] = [x(before.layer) + BOX.width, y(before.row)];
              const [x2, y2] = [x(next.layer), y(next.row)];
              const bend = (x2 - x1) / 2;
              path += `${step ? "L" : "M"}${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
            });
            const [startX, startY, endX, endY] = [x(from.layer) + BOX.width, y(from.row), x(to.layer), y(to.row)];
            return (
              <g key={index} stroke={lit ? "var(--ink)" : "var(--rest)"} strokeWidth={lit ? 1.5 : 1}>
                <path d={path} />
                {join.cardinality.startsWith("many") ? (
                  <path d={`M${startX} ${startY - 5}L${startX + 9} ${startY}L${startX} ${startY + 5}`} />
                ) : (
                  <path d={`M${startX + 6} ${startY - 5}V${startY + 5}`} />
                )}
                <path d={`M${endX - 6} ${endY - 5}V${endY + 5}`} />
              </g>
            );
          })}
        </svg>
        {[...at].map(([name, stop]) => (
          <Link
            key={name}
            href={`/catalog?view=tables&table=${name}`}
            scroll={false}
            aria-current={name === chosen ? "true" : undefined}
            className="absolute flex flex-col justify-center rounded border border-edge bg-page px-2.5 hover:border-ink aria-[current=true]:border-ink aria-[current=true]:bg-ink aria-[current=true]:text-page"
            style={{ insetInlineStart: x(stop.layer), top: y(stop.row) - BOX.height / 2, width: BOX.width, height: BOX.height }}
          >
            <span className="truncate font-semibold">{names.get(name)}</span>
            <span className="truncate font-mono text-xs">{name}</span>
          </Link>
        ))}
      </div>
      <ul className="border-t border-line md:sr-only">
        {catalog.joins.map((join) => (
          <li key={join.left + join.right + join.condition} className="border-b border-line py-2">
            <Link href={`/catalog?view=tables&table=${join.left}`} className="link">
              {names.get(join.left) ?? join.left}
            </Link>{" "}
            to{" "}
            <Link href={`/catalog?view=tables&table=${join.right}`} className="link">
              {names.get(join.right) ?? join.right}
            </Link>
            <span className="text-soft">
              {" "}
              on {keys(join)}, {words(join.cardinality).toLowerCase()}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
