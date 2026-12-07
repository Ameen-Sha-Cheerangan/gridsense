// Loading, error, empty and degraded states, used by every view (brief Section 7).
import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { ApiError } from "../api/client";

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="state state-loading" aria-busy="true">
      <span className="spinner" aria-hidden="true" /> {label}…
    </div>
  );
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const e = error instanceof ApiError ? error : null;
  const down = e?.unavailable;
  return (
    <div className={`state ${down ? "state-degraded" : "state-error"}`} role="alert">
      <span className="status-icon" aria-hidden="true">{down ? "◐" : "✕"}</span>
      <div>
        <strong>{down ? "Service unavailable" : "Something went wrong"}</strong>
        <p>{e?.message ?? (error instanceof Error ? error.message : "Unexpected error.")}</p>
        {e?.requestId && <p className="muted small">Request ID: <code>{e.requestId}</code></p>}
        {onRetry && <button className="btn btn-quiet" onClick={onRetry}>Try again</button>}
      </div>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="state state-empty">{children}</div>;
}

/** Renders a query's loading / error / empty states, or its data. */
export function QueryView<D>({ query, isEmpty, empty, label, children }: {
  query: UseQueryResult<D>;
  isEmpty?: (d: D) => boolean;
  empty?: ReactNode;
  label?: string;
  children: (d: D) => ReactNode;
}) {
  if (query.isPending) return <Loading label={label} />;
  if (query.isError) return <ErrorBox error={query.error} onRetry={() => query.refetch()} />;
  if (isEmpty?.(query.data)) return <Empty>{empty ?? "Nothing to show yet."}</Empty>;
  return <>{children(query.data)}</>;
}

/** A status chip that never relies on colour alone: icon + word. */
export function Status({ kind, children }: { kind: "good" | "warning" | "serious" | "critical" | "neutral"; children: ReactNode }) {
  const icon = { good: "✓", warning: "!", serious: "▲", critical: "✕", neutral: "•" }[kind];
  return (
    <span className={`chip chip-${kind}`}>
      <span aria-hidden="true">{icon}</span> {children}
    </span>
  );
}

export function Card({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      <header className="card-head">
        <h2>{title}</h2>
        {action}
      </header>
      {children}
    </section>
  );
}

const TZ = "Asia/Kolkata"; // the brief: store UTC, display in Asia/Kolkata
export const fmt = {
  num: (n: number | null | undefined, d = 0) => (n == null ? "–" : n.toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d })),
  pct: (n: number | null | undefined, d = 1) => (n == null ? "–" : `${(n * 100).toFixed(d)}%`),
  time: (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: TZ }) : "–"),
  hour: (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: TZ }),
};
