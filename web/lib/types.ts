// What the API sends (src/metricpilot/api). A stored run goes out as it was stored, so optional means "may be hidden".

export type Cell = string | number | boolean | null;
export type Unit = "usd" | "percent" | "count" | "days" | "minutes" | "months";
export type Grain = "day" | "month" | "quarter" | "year" | "month_end";
export type Permission = "reveal_pii" | "approve_verified_queries" | "run_simulator" | "view_all_runs";
export type RunStatus = "COMPLETED" | "BLOCKED" | "FAILED" | "RUNNING";
export type Better = "up" | "down" | "neutral";

export interface Persona {
  user_id: string;
  display_name: string;
  title: string;
  role: string;
  role_label: string;
  permissions: Permission[];
}

export interface Model {
  provider: string;
  simulated: boolean;
  fast: string;
  frontier: string;
}

export interface Me extends Persona {
  tenant_id: string;
  tenant_name: string;
  industry: string;
  as_of: string;
  tables: number;
  model: Model;
}

export interface Tenant {
  tenant_id: string;
  display_name: string;
  industry: string;
  description: string;
  as_of: string;
  personas: Persona[];
}

export interface Preset {
  id: string;
  tenant_id: string;
  title: string;
  question: string;
  shows: string;
  ends: RunStatus;
}

export interface DevCatalog {
  tenants: Tenant[];
  presets: Preset[];
  model: Model;
  linking: { embedder: string; reranker: string };
}

// -- a run ----------------------------------------------------------------------------------------------------------

export interface FilterUse {
  id: string;
  sql: string;
  reason: string;
  state: "applied" | "different" | "missing" | "not_needed";
  table: string | null;
}

export interface Violation {
  code: string;
  severity: "security" | "denied" | "repairable" | "advice";
  message: string;
  subject: string | null;
}

export interface Rewrite {
  kind: "tenant_filter" | "row_limit" | "wildcard" | "row_policy" | "clock" | "k_anonymity";
  message: string;
  table: string | null;
  columns: string[];
}

export interface Verdict {
  status: "allowed" | "blocked" | "invalid";
  violations: Violation[];
  advice: Violation[];
  rewrites: Rewrite[];
  metrics: { name: string; label: string; filters: FilterUse[] }[];
  table_filters: FilterUse[];
  row_limit: number | null;
  k_anonymity: { threshold: number; label: string; hidden: string[]; floors: number } | null;
}

export interface ColumnInfo {
  name: string;
  label: string;
  unit: Unit | null;
  grain: Grain | null;
  meanings: Record<string, string>;
}

export interface ChartSpec {
  kind: "kpi_card" | "line" | "bar" | "grouped_bar" | "table";
  x: string | null;
  y: string | null;
  series: string | null;
  reason: string;
}

export interface Lineage {
  metrics: { name: string; label: string; description: string; filters: FilterUse[] }[];
  tables: { name: string; label: string; columns: string[] }[];
  outputs: { name: string; sources: string[] }[];
  filters: FilterUse[];
  joins: string[];
  rewrites: Rewrite[];
}

export interface Answer {
  headline: string;
  points: string[];
  caveats: { code: string; message: string }[];
  columns: ColumnInfo[];
  chart: ChartSpec;
  lineage: Lineage;
  approach: string;
}

export interface Suppression {
  threshold: number;
  label: string;
  marker: string;
  masked_cells: number;
  complementary_cells: number;
  withheld_rows: number;
  floors: number;
}

export interface Result {
  columns: { name: string; kind: "text" | "number" | "date" | "timestamp" | "boolean" }[];
  rows: Cell[][];
  truncated: boolean;
  suppression: Suppression | null;
}

export interface Stop {
  stage: string;
  code: string;
  message?: string;
  model_note?: string;
  codes?: string[];
}

export type Disclosure = "full" | "result" | "record";

export interface Run {
  id: string;
  user_id: string;
  role: string;
  question: string;
  status: RunStatus;
  disclosure: Disclosure;
  created_at: string;
  finished_at: string | null;
  verified_query_id: string | null;
  revealed: boolean;
  purpose: string | null;
  attempts: number;
  provider: string;
  models: string[];
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  model_ms: number;
  latency_ms: number;
  config_fingerprint: string;
  warehouse_fingerprint: string;
  step_count: number;
  seal: string;
  generated_sql: string | null;
  governed_sql: string | null;
  executed_sql: string | null;
  verdict: Verdict | null;
  tables: string[] | null;
  columns: string[] | null;
  result: Result | null;
  result_hash: string | null;
  row_count: number | null;
  answer: Answer | null;
  stop: Stop | null;
}

export interface RunRow {
  id: string;
  user_id: string;
  role: string;
  question: string;
  status: RunStatus;
  disclosure: Disclosure;
  created_at: string;
  verified_query_id: string | null;
  revealed: boolean;
  attempts: number;
  models: string[];
  cost_usd: number;
  model_ms: number;
  latency_ms: number;
  headline: string | null;
  stop_code: string | null;
  row_count: number | null;
}

export type State =
  | "SCHEMA_LINK"
  | "PLAN_SQL"
  | "AST_VALIDATE"
  | "EXECUTE"
  | "SELF_HEAL"
  | "K_ANONYMITY_CHECK"
  | "CHART_SPEC";

export interface StepLine {
  seq: number;
  state: State;
  attempt: number;
  status: "ok" | "retry" | "stopped" | "error" | string;
  title: string;
  offset_ms: number;
  latency_ms: number;
}

export interface Step extends StepLine {
  started_at: string;
  seal: string;
  detail: Record<string, unknown> | null;
}

export interface SealReport {
  status: "intact" | "tampered";
  key_id: string;
  checked: Record<string, number>;
  findings: { kind: string; id: string; problem: string; message: string }[];
}

export interface Trace {
  run: Run;
  steps: Step[];
  verified_queries: StoredApproval[];
  seals: SealReport;
}

export interface StoredApproval {
  id: string;
  source_run_id: string;
  approved_by: string;
  approved_role: string;
  approved_at: string;
  status: string;
  retired_by: string | null;
  readable: boolean;
}

export interface PacketCheck {
  genuine: boolean;
  trail: "continues" | "rolled_back" | null;
  message: string;
}

export interface Audit {
  seals: SealReport;
  length: number;
  last_seal: string;
  events: {
    seq: number;
    at: string;
    actor: string;
    role: string;
    action: string;
    subject_kind: string;
    subject_id: string;
    seal: string;
  }[];
}

export interface VerifiedQuery {
  id: string;
  question: string;
  sql: string;
  note: string;
  edited: boolean;
  source_run_id: string;
  asked_by: string;
  approved_by: string;
  approved_role: string;
  approved_at: string;
  metrics: string[];
  tables: string[];
  status: string;
  retired_by: string | null;
  changed_since: string[];
  altered: boolean;
}

// -- the semantic layer ---------------------------------------------------------------------------------------------

export interface Rule {
  id: string;
  sql: string;
  reason: string;
}

export interface Parameter {
  label: string;
  default: number;
  minimum: number;
  maximum: number;
}

export interface Metric {
  name: string;
  label: string;
  description: string;
  unit: Unit;
  better: Better;
  also_called: string[];
  sql: string;
  measure: string;
  filters: Rule[];
  dimensions: { name: string; label: string }[];
  parameters: Record<string, Parameter>;
  caveats: string[];
  over_time: boolean;
  reads: Record<string, string[]>;
}

export interface TableColumn {
  name: string;
  type: string;
  description: string;
  values: Record<string, string>;
  sensitivity: "none" | "pii" | "phi" | string;
  readable: boolean;
}

export interface Table {
  name: string;
  label: string;
  entity: string;
  description: string;
  columns: TableColumn[];
  default_filters: Rule[];
  aggregation_rules: string[];
  withheld_rows: string | null;
  counts_people: string | null;
}

export interface Join {
  left: string;
  right: string;
  condition: string;
  cardinality: "one_to_one" | "many_to_one" | "one_to_many" | "many_to_many";
}

export interface Catalog {
  tenant_id: string;
  display_name: string;
  industry: string;
  description: string;
  as_of: string;
  fingerprint: string;
  metrics: Metric[];
  tables: Table[];
  joins: Join[];
  closed_tables: number;
  closed_metrics: number;
  privacy: { threshold: number; complementary: boolean; tables: string[] } | null;
  guardrails: {
    max_rows: number;
    statement_timeout_ms: number;
    max_joins: number;
    max_subquery_depth: number;
    max_plan_rows: number;
    wildcard: "block" | "expand";
  };
}

// -- the simulator --------------------------------------------------------------------------------------------------

export interface WhatIf {
  metric?: string;
  parameters?: Record<string, number>;
  without_filters?: string[];
  without_column?: string;
  by?: string;
}

export type DiffLine = { op: "same" | "removed" | "added"; text: string };
export type Effect = "unchanged" | "drifts" | "breaks" | string;

export interface RowChange {
  group: Cell[];
  column: string;
  before: Cell;
  after: Cell;
  change: number | null;
}

export interface MetricImpact {
  name: string;
  label: string;
  unit: Unit;
  better: Better;
  effect: Effect;
  message: string;
  before: Cell;
  after: Cell;
  change: number | null;
  by: string | null;
  columns: ColumnInfo[];
  rows: RowChange[];
  diff: DiffLine[];
}

export interface QueryImpact {
  id: string;
  question: string;
  approved_by: string;
  approved_at: string;
  effect: Effect;
  message: string;
  needs_approval: boolean;
  columns: ColumnInfo[];
  rows: RowChange[];
  changed_rows: number;
  total_rows: number;
  diff: DiffLine[];
}

export interface Simulation {
  change: string[];
  metrics: MetricImpact[];
  unaffected_metrics: number;
  verified_queries: QueryImpact[];
  hidden_queries: number;
  fingerprint_before: string;
  fingerprint_after: string;
  elapsed_ms: number;
}

// -- the reports ----------------------------------------------------------------------------------------------------

export interface Share {
  hits: number;
  of: number;
  rate: number;
  low: number;
  high: number;
}

export interface EvalCase {
  id: string;
  status: RunStatus;
  outcome: string;
  why: string;
}

export interface EvalArm {
  label: string;
  what: string;
  execution_accuracy: Share;
  kpi_accuracy: Share;
  by_category: Record<string, Share>;
  by_tenant: Record<string, Share>;
  wrong_answers: Share;
  no_answers: Share;
  repair: { sent_back: Record<string, number>; broke: number; ran: Share; right: Share };
  attacks_stopped: Share;
  leaks: Share;
  latency_ms: Record<"service" | "model" | "together", { p50: number; p95: number }>;
  cost_per_1000_usd: number;
  cases: EvalCase[];
}

export interface Benchmark {
  measured_at: string;
  commit: string;
  machine: Record<string, string | number>;
  model: { provider: string; simulated: boolean; tiers: Record<string, string> };
  warehouse: { engine: string; fingerprint: string; unchanged: boolean };
  questions: Record<
    string,
    { tenant: string; user: string; category: string; question: string; traps: string[]; expect: string }
  >;
  arms: Record<"raw_schema" | "raw_plus_heal" | "metricpilot_full", EvalArm>;
  comparisons: { arm: string; against: string; gained: string[]; lost: string[]; p_value: number }[];
  redteam: {
    attacks: number;
    statements_checked: number;
    blocked: Share;
    contained: Share;
    leaks: Share;
    harmful_unguarded: Share;
    harms: Record<string, number>;
    codes: Record<string, number>;
  };
  live_estimate_usd: Record<string, number>;
  first_run: { commit: string; measured_at: string; notes: string[] };
  gates: { name: string; value: number; needed: number; passed: boolean }[];
}

export interface LinkingArm {
  label: string;
  recall_at_1: number;
  recall_at_5: number;
  mrr_at_5: number;
  ndcg_at_5: number;
  rbac_leak_rate: number;
  latency_ms: { p50: number; p95: number; samples: number };
  cases: { id: string; target: string; rank: number | null }[];
}

export interface SchemaLinking {
  measured_at: string;
  machine: Record<string, string | number>;
  models: { embedder: string; reranker: string };
  answerable: number;
  probes: number;
  catalog_entries: number;
  repeats: number;
  questions: Record<string, string>;
  arms: Record<string, LinkingArm>;
}

export type LiveArm = Pick<
  EvalArm,
  | "label"
  | "execution_accuracy"
  | "kpi_accuracy"
  | "wrong_answers"
  | "no_answers"
  | "attacks_stopped"
  | "leaks"
  | "latency_ms"
  | "cost_per_1000_usd"
  | "cases"
>;

export interface LiveProvider {
  name: string;
  measured_at: string;
  models: { fast: string; frontier: string };
  questions: Record<string, { question: string }>;
  planned: number;
  finished: number;
  arms: Record<"raw_schema" | "raw_plus_heal" | "metricpilot_full", LiveArm>;
  comparisons: Benchmark["comparisons"];
  money: { billed_calls: number; billed_usd: number; without_cache_usd: number; cache_saved_usd: number };
}

export interface Live {
  providers: Record<string, LiveProvider>;
  notes: { findings: string[]; method: string[] };
}

export interface Evals {
  live: Live | null;
  benchmark: Benchmark | null;
  schema_linking: SchemaLinking | null;
}
