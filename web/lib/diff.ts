import type { DiffLine } from "./types.ts";

/** What has to change in one text to get the other, line by line: the longest common subsequence stays. */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before.split("\n");
  const b = after.split("\n");
  // common[i][j]: how many lines a[i..] and b[j..] have in common, in order
  const common = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      common[i]![j] = a[i] === b[j] ? common[i + 1]![j + 1]! + 1 : Math.max(common[i + 1]![j]!, common[i]![j + 1]!);

  const found: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      found.push({ op: "same", text: a[i]! });
      i++;
      j++;
    } else if (j >= b.length || (i < a.length && common[i + 1]![j]! >= common[i]![j + 1]!)) {
      found.push({ op: "removed", text: a[i++]! });
    } else {
      found.push({ op: "added", text: b[j++]! });
    }
  }
  return found;
}

export interface Hunk {
  skipped: number; // unchanged lines left out before this part
  lines: (DiffLine & { before: number | null; after: number | null })[];
}

/** The changed lines with a few around them. What is left out is counted, not hidden. */
export function hunks(lines: DiffLine[], around = 3): { parts: Hunk[]; rest: number } {
  let before = 0;
  let after = 0;
  const numbered = lines.map((line) => ({
    ...line,
    before: line.op === "added" ? null : ++before,
    after: line.op === "removed" ? null : ++after,
  }));
  const near = numbered.map((_, at) =>
    lines.slice(Math.max(0, at - around), at + around + 1).some((line) => line.op !== "same"),
  );
  const parts: Hunk[] = [];
  let skipped = 0;
  numbered.forEach((line, at) => {
    if (!near[at]) skipped++;
    else if (at > 0 && near[at - 1]) parts.at(-1)!.lines.push(line);
    else {
      parts.push({ skipped, lines: [line] });
      skipped = 0;
    }
  });
  return { parts, rest: skipped };
}
