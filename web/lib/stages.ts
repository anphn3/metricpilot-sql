import type { State, StepLine } from "./types.ts";

export const STAGE: Record<State, string> = {
  SCHEMA_LINK: "Look up",
  PLAN_SQL: "Write SQL",
  AST_VALIDATE: "Check SQL",
  EXECUTE: "Run",
  SELF_HEAL: "Repair",
  K_ANONYMITY_CHECK: "Privacy",
  CHART_SPEC: "Chart",
};

/** What the service does while the reader waits for the next step. */
export function upcoming(last: StepLine | undefined): string {
  if (!last) return "Looking up tables and metrics";
  const failed = last.status !== "ok";
  switch (last.state) {
    case "SCHEMA_LINK":
      return "Writing the SQL";
    case "PLAN_SQL":
      return "Checking the SQL";
    case "AST_VALIDATE":
      return failed ? "Preparing a second attempt" : "Running it on the warehouse";
    case "EXECUTE":
      return failed ? "Preparing a second attempt" : "Checking the size of each group";
    case "SELF_HEAL":
      return "Writing the SQL again";
    default:
      return "Putting the answer together";
  }
}
