# Chart

Stack: Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4. No component kit, no chart library.
Platforms: web, desktop first, usable at 375 px
Visits: on

## Top tasks
1. Ask a question and decide whether to trust the answer (`/copilot`)
2. Find out why a run ended the way it did, and prove nobody changed the record (`/traces/[runId]`)
3. See what a changed definition would do before anyone changes it (`/simulator`)

## Users and context
At a desk, many times a day. An analyst asks. A data lead or an auditor reads the same screen later and has to be able
to check it: what was asked, which rules applied, what ran, who approved it.

## Direction
- Product: answers questions about a hospital's or a software company's numbers, and shows which rule put which line
  into the SQL behind the answer.
- Use: at a desk all day, next to a database client and a spreadsheet. Dense, keyboard first, printable.
- Character: exact, forthcoming, a little dry.
- Bright spot: the SQL beside the answer. Lines that a rule wrote stand in ink, the model's own lines stay gray.
- Signature: margin notes. Every line that a rule wrote carries its reason in the margin, keyed by line number, the way
  an annotated edition explains its text. The same component explains a metric in the catalog, a blocked statement and
  a repaired query.

## Brand
- Color: none exists. Ink is the accent (`#0A0A0A` on white, `#EDEDED` on black).
- Type: none exists. The system typeface, and the system's monospace face for SQL, ids and hashes.
- Keep: the five section names and their URLs from docs/PHASE2_SPEC.md
- Style: monochrome, 2026-12-28

## Accepted
- The palette tell in section 6 of tells.md (one black accent): comes with the monochrome style, and there is no brand
  color to use instead. Status colors carry meaning. Accepted with the style on 2026-12-28.

## Off limits
- Nothing. The dashboard is new.
