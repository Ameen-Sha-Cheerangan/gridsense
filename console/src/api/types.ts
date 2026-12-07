// Response and request shapes, matching contracts/api/*.yaml and the services' OpenAPI.

export type Role = "operator" | "engineer" | "planner" | "admin";

export interface ErrorEnvelope { code: string; message: string; request_id: string }
export interface Token { access_token: string; token_type?: string; expires_in: number }
export interface User { username: string; role: Role }

// ---- platform ----
export interface PipelineRun {
  run_id: string; status: "running" | "success" | "failed"; started: string; finished: string | null;
  rows_in: number | null; rows_quarantined: number | null; quarantine_rate: number | null;
}
export interface PipelineStatus {
  runs: PipelineRun[]; quarantine_by_reason: Record<string, number>; freshness: Record<string, string | null>;
}
export interface DriftItem {
  model: string; feature: string; psi: number; ks?: number | null; status: "stable" | "moderate" | "major" | string;
  reference_period: string; current_period: string;
}
export interface DriftReport { items: DriftItem[] }
export interface ModelEntry {
  name: string; champion: string | null; challenger: string | null;
  metric: number | null; metric_name?: string | null; gate?: string | null;
  champion_standin?: boolean | null;
}
export interface ModelList { models: ModelEntry[]; source: string }
export interface ServiceState {
  service: string; status: "up" | "degraded" | "down"; latency_ms: number | null;
  version: string | null; git_sha: string | null; model: string | null; error?: string | null;
}
export interface ServiceStatus { overall: "healthy" | "degraded" | "down"; services: ServiceState[] }
export interface RawFile { name: string; size: number; modified: string | null; md5: string | null }
export interface RawFileList { source: "blob" | "local"; container: string | null; items: RawFile[] }
export interface RawUpload extends RawFile {
  columns: string[]; checked_against: string; replaces: boolean; storage: string; kept_previous: boolean;
}
export interface GateCheck { passed: boolean; detail: string }
export interface Release {
  model: string; action: "register" | "promote" | "reject" | "rollback" | "needs_reevaluation" | string;
  from_version: string | null; to_version: string | null; decided_by: string; reason: string | null;
  detail: { checks?: Record<string, GateCheck> } | null; ts: string;
}
export interface ReleaseList { items: Release[] }
export interface ErrorDrift {
  model_version: string; recent_wape: number | null; reference_wape: number | null; last_day: string | null;
  served: boolean; ratio: number | null; status: "stable" | "drift" | "no_data";
}
export interface LabelDrift {
  recent_rate: number | null; reference_rate: number | null; change: number | null; status: "stable" | "drift" | "no_data";
  last_day: string | null; recent_inspected: number; reference_inspected: number;
}
export interface FeederStaleness { feeder_id: string; last_actual: string | null; hours_behind: number | null; stale: boolean }
export interface Monitoring {
  served: Record<string, string | null>; standin_champions?: string[];
  error_drift: ErrorDrift[]; label_drift: LabelDrift;
  staleness: FeederStaleness[]; stale_feeders: string[]; data_drift: DriftItem[];
  retrain: Record<string, { needed: boolean; reasons: string[] }>;
  thresholds: Record<string, number>;
}
export interface GateResult {
  model: string; decision: "promote" | "reject" | "needs_reevaluation" | "nothing_to_gate"; reason?: string;
  champion: string | null; challenger: string | null; checks?: Record<string, GateCheck>;
  release?: { reloaded: boolean; healthy: boolean; service?: string };
}
export interface RollbackResult {
  model: string; rolled_back: boolean; reason?: string; from_version?: string; to_version?: string;
  release?: { reloaded: boolean; healthy: boolean; service?: string };
}

// ---- anomaly ----
export interface Anomaly {
  meter_id: string; score: number; rank: number; reasons: string[];
  model_version: string; run_id?: string | null; scored_at?: string | null;
}
export interface AnomalyList { items: Anomaly[]; model_version: string }
export interface AnomalyDetail {
  meter_id: string; feeder_id: string; category: string;
  history_kwh: number[]; peer_band_kwh: number[]; features: Record<string, number | null>;
}
export type Outcome = "confirmed" | "false_positive" | "no_issue" | "access_denied";
export interface FeedbackIn { outcome: Outcome; inspector?: string; notes?: string }
export interface Feedback { inspection_id: string; status: string }

// ---- forecast ----
export interface FeederPeak { feeder_id: string; peak_kw: number; peak_ts: string; energy_kwh: number }
export interface ForecastSummary { items: FeederPeak[]; model_version: string }
export interface ForecastPoint { target_ts: string; predicted_kw: number; lower_kw?: number | null; upper_kw?: number | null }
export interface Forecast {
  feeder_id: string; model_version: string; points: ForecastPoint[];
  last_actual?: string | null; data_stale?: boolean;
}
export interface Accuracy {
  feeder_id: string; window: string; wape: number | null; rmse: number | null; model_version: string;
  baselines: Record<string, unknown>;
}

// ---- knowledge ----
export interface Citation {
  document: string; section: string; page: number; score: number; snippet: string;
  effective?: string | null; verified?: boolean;
}
/** How an answer was produced (contracts/api/knowledge.yaml, Generation). */
export interface Generation {
  mode: "llm" | "quote" | "none"; model: string | null; prompt_version: string | null;
  fallback: string | null; unsupported_claims: number;
}
export interface Answer {
  answer: string | null; refused: boolean; reason: string | null; citations: Citation[]; index_version: string;
  generation?: Generation;
}
/** POST /ask/feedback: the answer goes back exactly as /ask returned it (contracts/api/knowledge.yaml). */
export interface AnswerFeedbackIn { question: string; answer: Answer; rating: "up" | "down"; note?: string }
export interface AnswerFeedback { feedback_id: number; status: string; created_at: string }
export interface Doc { doc_id: string; title: string; version: string; effective: string | null; status: string }
export interface DocList { items: Doc[] }

// ---- agent ----
export type RunStatus = "running" | "pending_approval" | "approved" | "rejected" | "escalated" | "failed";
export interface Run { run_id: string; status: RunStatus; priority_score: number | null }
export interface RunList { items: Run[] }
export interface Step { step_no: number; tool: string; args: Record<string, unknown>; result: Record<string, unknown>; ts: string }
/** Which extractor, planner, prompts and model made the plan; "llm-planner-2, then rules-planner-1" is a hand-over. */
export interface PlanVersions {
  extractor: string; planner: string; prompt: { extract?: string; plan?: string } | null; model?: string | null;
}
/** The approve endpoint's dispatch result: one per run (key dispatch:<run_id>). */
export interface Dispatch {
  idempotency_key: string; dispatched: boolean; replayed?: boolean; crew_id: string | null; status: string | null;
}
export interface Approval {
  decision: "approve" | "reject"; by: string; at: string; notes: string | null; edits: Record<string, unknown>;
  final: Record<string, unknown>; ticket_id: string | null; dispatch: Dispatch | null; idempotency_key: string | null;
}
/** The contract leaves the plan open (type: object); these are the fields the agent writes today. */
export interface Plan {
  action?: string; category?: string; feeder_id?: string | null; crew?: string | null; procedure?: string | null;
  hazard?: boolean; reason?: string; customer_message?: string; limitations?: string[]; degraded?: boolean;
  notes?: string[];
  versions?: PlanVersions; ticket_id?: string; approval?: Approval;
  [key: string]: unknown;
}
export interface RunDetail {
  run_id: string; status: RunStatus; steps: Step[];
  plan: Plan | null; priority_breakdown: Record<string, unknown> | null;
}
export interface DecisionResult extends Run { ticket_id: string | null; dispatch: Dispatch | null }
export interface ComplaintIn { text: string; consumer_ref?: string; area_text?: string; channel?: string }
export interface Decision { decision: "approve" | "reject"; approved_by?: string; notes?: string }
export interface Briefing { text: string; sources: string[] }
