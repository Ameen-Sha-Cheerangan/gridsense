// Typed API client. Every call goes through the gateway (same origin), carries the token and a request ID,
// and turns the services' error envelope {code, message, request_id} into an ApiError.
import type * as T from "./types";

const BASE = "/api/v1";
const TOKEN_KEY = "gridsense.token";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public requestId: string | null,
  ) {
    super(message);
  }
  /** 503 from the gateway or a network failure: the service is down, not the request wrong. */
  get unavailable() {
    return this.status === 0 || this.status === 502 || this.status === 503 || this.status === 504;
  }
}

export const tokenStore = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (t: string) => sessionStorage.setItem(TOKEN_KEY, t),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
};

let onUnauthorized: () => void = () => {};
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn;
}

async function request<R>(method: string, path: string, body?: unknown, auth = true,
                           extra: Record<string, string> = {}): Promise<R> {
  const requestId = crypto.randomUUID().replace(/-/g, "");
  const headers: Record<string, string> = { ...extra, "X-Request-ID": requestId };
  const form = body instanceof FormData;
  if (body !== undefined && !form) headers["Content-Type"] = "application/json";
  const token = tokenStore.get();
  if (auth && token) headers.Authorization = `Bearer ${token}`;
  let res: Response;
  try {
    res = await fetch(BASE + path, { method, headers, body: body === undefined ? undefined : form ? body : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, "network_error", "Cannot reach the server.", requestId);
  }
  const text = await res.text();
  const data = text ? safeJson(text) : null;
  if (!res.ok) {
    const env = (data ?? {}) as Partial<T.ErrorEnvelope>;
    if (res.status === 401 && auth) onUnauthorized();
    throw new ApiError(res.status, env.code ?? "http_error", messageFor(res.status, env.message),
      env.request_id ?? res.headers.get("X-Request-ID") ?? requestId);
  }
  return data as R;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function messageFor(status: number, message?: string): string {
  if (status === 403) return "Your role does not have access to this.";
  if (status === 503 || status === 502) return "This service is not available right now.";
  return message ?? `Request failed (${status}).`;
}

/** Reads a server-sent-events stream with fetch (EventSource cannot send the token). Calls onEvent for each
 *  `event:` / `data:` block as it arrives; aborting `signal` stops reading. */
async function stream(path: string, onEvent: (event: string, data: unknown) => void, signal: AbortSignal): Promise<void> {
  const requestId = crypto.randomUUID().replace(/-/g, "");
  const headers: Record<string, string> = { "X-Request-ID": requestId, Accept: "text/event-stream" };
  const token = tokenStore.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  let res: Response;
  try {
    res = await fetch(BASE + path, { headers, signal });
  } catch (e) {
    if (signal.aborted) throw e;
    throw new ApiError(0, "network_error", "Cannot reach the server.", requestId);
  }
  if (!res.ok || !res.body) {
    const env = (safeJson(await res.text()) ?? {}) as Partial<T.ErrorEnvelope>;
    if (res.status === 401) onUnauthorized();
    throw new ApiError(res.status, env.code ?? "http_error", messageFor(res.status, env.message), env.request_id ?? requestId);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {          // a blank line ends one event
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = "message", data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (data) onEvent(event, safeJson(data));
    }
  }
}

const q = (params: Record<string, string | number | undefined>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") s.set(k, String(v));
  const str = s.toString();
  return str ? `?${str}` : "";
};

export const api = {
  login: (username: string, password: string) =>
    request<T.Token>("POST", "/auth/login", { username, password }, false),
  me: () => request<T.User>("GET", "/auth/me"),

  pipelineStatus: () => request<T.PipelineStatus>("GET", "/platform/pipeline-status"),
  drift: () => request<T.DriftReport>("GET", "/platform/drift"),
  models: () => request<T.ModelList>("GET", "/platform/models"),
  services: () => request<T.ServiceStatus>("GET", "/platform/services"),
  rawFiles: () => request<T.RawFileList>("GET", "/platform/raw-files"),
  uploadRaw: (file: File, name: string) => {
    const f = new FormData();
    f.append("file", file);
    f.append("name", name);
    return request<T.RawUpload>("POST", "/platform/raw-files", f);
  },
  monitoring: () => request<T.Monitoring>("GET", "/platform/monitoring"),
  releases: (limit = 20) => request<T.ReleaseList>("GET", `/platform/releases${q({ limit })}`),
  gate: (name: string, acceptNewHoldout = false) =>
    request<T.GateResult>("POST", `/platform/models/${encodeURIComponent(name)}/gate${acceptNewHoldout ? "?accept_new_holdout=true" : ""}`),
  rollback: (name: string) => request<T.RollbackResult>("POST", `/platform/models/${encodeURIComponent(name)}/rollback`),

  anomalies: (p: { feeder_id?: string; top_k?: number } = {}) =>
    request<T.AnomalyList>("GET", `/anomalies${q(p)}`),
  anomaly: (meterId: string) => request<T.AnomalyDetail>("GET", `/anomalies/${encodeURIComponent(meterId)}`),
  feedback: (meterId: string, body: T.FeedbackIn) =>
    request<T.Feedback>("POST", `/anomalies/${encodeURIComponent(meterId)}/feedback`, body),

  forecastSummary: () => request<T.ForecastSummary>("GET", "/forecast/summary"),
  forecast: (feederId: string) => request<T.Forecast>("GET", `/forecast/${encodeURIComponent(feederId)}`),
  accuracy: (feederId: string) => request<T.Accuracy>("GET", `/forecast/${encodeURIComponent(feederId)}/accuracy`),

  ask: (question: string, includeSuperseded = false) =>
    request<T.Answer>("POST", "/ask", { question, filters: includeSuperseded ? { include_superseded: true } : {} }),
  answerFeedback: (body: T.AnswerFeedbackIn) => request<T.AnswerFeedback>("POST", "/ask/feedback", body),
  documents: () => request<T.DocList>("GET", "/documents"),

  triage: (body: T.ComplaintIn) => request<T.Run>("POST", "/triage", body),
  runs: () => request<T.RunList>("GET", "/runs"),
  run: (runId: string) => request<T.RunDetail>("GET", `/runs/${encodeURIComponent(runId)}`),
  /** The run's steps as `step` events, then one `done` event (contracts/api/agent.yaml). */
  streamRun: (runId: string, onEvent: (event: string, data: unknown) => void, signal: AbortSignal) =>
    stream(`/runs/${encodeURIComponent(runId)}/stream`, onEvent, signal),
  /** The same idempotencyKey on a retried request gets the first answer again instead of 409. */
  decide: (runId: string, body: T.Decision, idempotencyKey: string) =>
    request<T.DecisionResult>("POST", `/runs/${encodeURIComponent(runId)}/approve`, body, true, { "Idempotency-Key": idempotencyKey }),
  briefing: () => request<T.Briefing>("POST", "/briefing", {}),
};
