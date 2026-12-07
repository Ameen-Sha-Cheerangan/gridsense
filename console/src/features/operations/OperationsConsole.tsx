import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../../api/client";
import type { Plan, PlanVersions, RunDetail, RunStatus, Step } from "../../api/types";
import { useAuth } from "../../app/auth";
import { Card, ErrorBox, fmt, QueryView, Status } from "../../shared/states";

export const STATUS: Record<RunStatus, { kind: "good" | "warning" | "serious" | "critical" | "neutral"; label: string }> = {
  running: { kind: "neutral", label: "Working" },
  pending_approval: { kind: "warning", label: "Waiting for approval" },
  escalated: { kind: "critical", label: "Escalated" },
  approved: { kind: "good", label: "Approved" },
  rejected: { kind: "neutral", label: "Rejected" },
  failed: { kind: "serious", label: "Failed" },
};

const TOOL_NAMES: Record<string, string> = {
  extract: "Read the complaint", locate_feeder: "Find the feeder", feeder_status: "Check known outages",
  nearby_complaints: "Look for similar complaints", forecast: "Check the load forecast", anomalies: "Check suspicious meters",
  procedure: "Find the procedure", context: "Check customers and crews",
  planner: "Planner", draft_ticket: "Draft the ticket",
};

/** "extractor: ..." and "planner: ..." limitations mean the language model was replaced by the rules. */
const isHandOver = (l: string) => l.startsWith("extractor:") || l.startsWith("planner:");

function versionsText(v: PlanVersions): string {
  const prompts = v.prompt ? Object.entries(v.prompt).map(([k, p]) => `${k} ${p}`).join(", ") : "none";
  return `Extractor ${v.extractor} · planner ${v.planner} · prompts ${prompts} · model ${v.model ?? "none (rules)"}`;
}

export function OperationsConsole() {
  const [params, setParams] = useSearchParams();
  const selected = params.get("run");
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: 15_000 });

  return (
    <div className="page">
      <header className="page-head">
        <h1>Operations Console</h1>
        <p className="muted">The assistant reads each complaint, gathers evidence and proposes an action. Nothing happens until you approve.</p>
      </header>
      <NewComplaint onCreated={(id) => setParams({ run: id })} />
      <div className="grid-2 wide-left">
        <Card title="Complaints, highest priority first">
          <QueryView query={runs} isEmpty={(d) => !d.items.length} empty="No complaints yet.">
            {(d) => (
              <ul className="ranked">
                {[...d.items].sort((a, b) => (b.priority_score ?? 0) - (a.priority_score ?? 0)).map((r) => (
                  <li key={r.run_id}>
                    <button className={`row-btn ${selected === r.run_id ? "active" : ""}`} onClick={() => setParams({ run: r.run_id })}>
                      <span className="grow"><strong>{r.run_id}</strong></span>
                      <Status kind={STATUS[r.status].kind}>{STATUS[r.status].label}</Status>
                      <span className="score" title="Priority score">{fmt.num(r.priority_score, 1)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </QueryView>
        </Card>
        {selected ? <RunView key={selected} runId={selected} /> : <Card title="Proposal"><p className="muted">Pick a complaint to review its proposal.</p></Card>}
      </div>
    </div>
  );
}

function NewComplaint({ onCreated }: { onCreated: (id: string) => void }) {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [ref, setRef] = useState("");
  const send = useMutation({
    mutationFn: () => api.triage({ text, consumer_ref: ref || undefined, channel: "console" }),
    onSuccess: (r) => { setText(""); setRef(""); qc.invalidateQueries({ queryKey: ["runs"] }); onCreated(r.run_id); },
  });
  return (
    <Card title="New complaint">
      <form className="form inline" onSubmit={(e) => { e.preventDefault(); send.mutate(); }}>
        <label className="grow">What the customer said
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} required minLength={3} maxLength={2000}
                    placeholder="e.g. No power on our street since 6 pm, meter M000346" />
        </label>
        <label>Consumer ref (optional) <input value={ref} onChange={(e) => setRef(e.target.value)} size={12} /></label>
        <button className="btn" disabled={send.isPending || text.trim().length < 3}>{send.isPending ? "Triaging…" : "Triage"}</button>
      </form>
      {send.isError && <ErrorBox error={send.error} />}
    </Card>
  );
}

function RunView({ runId }: { runId: string }) {
  const run = useQuery({
    queryKey: ["run", runId], queryFn: () => api.run(runId),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 1500 : false),
  });
  return (
    <Card title={`Proposal ${runId}`}>
      <QueryView query={run}>{(d) => <RunBody d={d} />}</QueryView>
    </Card>
  );
}

function RunBody({ d }: { d: RunDetail }) {
  const plan: Plan = d.plan ?? {};
  const limitations = plan.limitations ?? [];
  const notes = plan.notes ?? [];
  const handOvers = limitations.filter(isHandOver);
  const missing = limitations.filter((l) => !isHandOver(l));
  const draft = d.steps.find((s) => s.tool === "draft_ticket")?.result as { ticket_id?: string; summary?: string } | undefined;
  const terms = (d.priority_breakdown?.terms ?? {}) as unknown as Record<string, number>;
  return (
    <>
      <p><Status kind={STATUS[d.status].kind}>{STATUS[d.status].label}</Status></p>
      {handOvers.length > 0 && (
        <div className="state state-degraded" role="status">
          <span className="status-icon" aria-hidden="true">◐</span>
          <div><strong>Handed to the rules: the language model was not used for part of this plan.</strong>
            <ul className="small">{handOvers.map((l) => <li key={l}>{l}</li>)}</ul></div>
        </div>
      )}
      {missing.length > 0 && (
        <div className="state state-degraded" role="status">
          <span className="status-icon" aria-hidden="true">◐</span>
          <div><strong>Some evidence was unavailable.</strong>
            <ul className="small">{missing.map((l) => <li key={l}>{l}</li>)}</ul></div>
        </div>
      )}
      <dl className="facts">
        <div><dt>Type</dt><dd>{String(plan.category ?? "–").replace(/_/g, " ")}</dd></div>
        <div><dt>Feeder</dt><dd>{String(plan.feeder_id ?? "unknown")}</dd></div>
        <div><dt>Proposed action</dt><dd><strong>{String(plan.action ?? "–").replace(/_/g, " ")}</strong></dd></div>
        <div><dt>Crew</dt><dd>{String(plan.crew ?? "–")}</dd></div>
        <div><dt>Procedure</dt><dd>{String(plan.procedure ?? "–")}</dd></div>
        {Boolean(plan.hazard) && <div><dt>Safety</dt><dd><Status kind="critical">Hazard reported</Status></dd></div>}
      </dl>
      {notes.length > 0 && (
        <><h3>Notes for the approver</h3><ul className="small">{notes.map((n) => <li key={n}>{n}</li>)}</ul></>
      )}
      {typeof plan.customer_message === "string" && (
        <><h3>Message to the customer</h3><blockquote>{plan.customer_message}</blockquote></>
      )}
      <Ticket plan={plan} draft={draft} />
      {Object.keys(terms).length > 0 && (
        <p className="small muted">Priority: {Object.entries(terms).filter(([, v]) => v > 0).map(([k, v]) => `${k.replace(/_/g, " ")} ${v.toFixed(1)}`).join(" + ") || "no factors"}</p>
      )}
      <Trace key={d.status} runId={d.run_id} />
      {plan.versions && <p className="small muted">{versionsText(plan.versions)}</p>}
      {(d.status === "pending_approval" || d.status === "escalated") && <Decide runId={d.run_id} plan={plan} />}
    </>
  );
}

/** The run's steps from GET /runs/{id}/stream, each shown as it arrives. Cancel stops reading and keeps the steps
 *  already received. Keyed by the run's status, so a run that finishes is streamed again. */
function Trace({ runId }: { runId: string }) {
  const [steps, setSteps] = useState<Step[]>([]);
  const [phase, setPhase] = useState<"streaming" | "done" | "cancelled" | "failed">("streaming");
  const [error, setError] = useState<unknown>(null);
  const ctrl = useRef<AbortController | null>(null);
  useEffect(() => {
    const c = new AbortController();
    ctrl.current = c;
    setSteps([]);
    setPhase("streaming");
    api.streamRun(runId, (event, data) => {
      if (event === "step") setSteps((s) => [...s, data as Step]);
      if (event === "done") setPhase("done");
    }, c.signal)
      .then(() => setPhase((p) => (p === "streaming" ? "done" : p)))
      .catch((e) => { if (!c.signal.aborted) { setError(e); setPhase("failed"); } });
    return () => c.abort();
  }, [runId]);
  const cancel = () => { ctrl.current?.abort(); setPhase("cancelled"); };
  return (
    <>
      <h3>Evidence gathered</h3>
      <p className="small" role="status">
        {phase === "streaming" && <><span className="spinner" aria-hidden="true" /> Receiving steps… {steps.length} so far{" "}
          <button className="btn btn-quiet small" onClick={cancel}>Cancel</button></>}
        {phase === "done" && `${steps.length} steps`}
        {phase === "cancelled" && <Status kind="warning">Cancelled after {steps.length} steps: the trace below is partial</Status>}
      </p>
      {phase === "failed" && <ErrorBox error={error} />}
      <ol className="steps">{steps.map((s) => (
        <li key={s.step_no}>
          <details>
            <summary><strong>{TOOL_NAMES[s.tool] ?? s.tool}</strong>{" "}
              {s.result.ok === false ? <Status kind="serious">unavailable</Status> : null}</summary>
            <code className="small block">{JSON.stringify(s.result)}</code>
          </details>
        </li>
      ))}</ol>
    </>
  );
}

/** The ticket drafted at triage, then what the decision did with it: opened (and the crew sent) or cancelled. */
function Ticket({ plan, draft }: { plan: Plan; draft?: { ticket_id?: string; summary?: string } }) {
  const a = plan.approval;
  if (!draft && !a) return null;
  return (
    <>
      <h3>Ticket</h3>
      {draft && (
        <p className="small"><strong>{draft.ticket_id}</strong>{" "}
          {!a && <Status kind="neutral">Draft, opens on approval</Status>}<span className="block muted">{draft.summary}</span></p>
      )}
      {a && (
        <p className="small">
          {a.decision === "approve" ? <Status kind="good">Opened as {a.ticket_id}</Status> : <Status kind="neutral">Cancelled</Status>}{" "}
          by {a.by}, {fmt.time(a.at)}{a.notes && ` · note: ${a.notes}`}
        </p>
      )}
      {a?.dispatch && (
        <p className="small">
          {a.dispatch.dispatched ? <Status kind="good">Crew {a.dispatch.crew_id} dispatched</Status>
            : <Status kind="warning">Crew {a.dispatch.crew_id} not sent: {(a.dispatch.status ?? "").replace(/_/g, " ")}</Status>}{" "}
          <span className="muted">key {a.dispatch.idempotency_key}</span>
        </p>
      )}
    </>
  );
}

/** What approving or rejecting will do, said before the operator confirms. */
function consequence(decision: "approve" | "reject", runId: string, plan: Plan): string {
  if (decision === "reject") return "The proposal is closed and its draft ticket cancelled. No crew is sent.";
  const crew = plan.action === "dispatch" && plan.crew ? ` Crew ${String(plan.crew)} is sent to feeder ${String(plan.feeder_id)}.` : " No crew is sent.";
  return `Ticket T-${runId} is opened.${crew} This cannot be undone from the console.`;
}

function Decide({ runId, plan }: { runId: string; plan: Plan }) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [notes, setNotes] = useState("");
  // One key per decision the operator asks for: pressing Confirm again after an error resends the same key,
  // so the server answers the retry with its first answer instead of deciding twice (409).
  const [confirm, setConfirm] = useState<{ decision: "approve" | "reject"; key: string } | null>(null);
  const decide = useMutation({
    mutationFn: (c: { decision: "approve" | "reject"; key: string }) =>
      api.decide(runId, { decision: c.decision, approved_by: user?.username, notes: notes || undefined }, c.key),
    onSuccess: () => { setConfirm(null); qc.invalidateQueries({ queryKey: ["run", runId] }); qc.invalidateQueries({ queryKey: ["runs"] }); },
  });
  const ask = (decision: "approve" | "reject") => { decide.reset(); setConfirm({ decision, key: crypto.randomUUID() }); };
  return (
    <div className="form decide">
      <label>Note (optional) <input value={notes} onChange={(e) => setNotes(e.target.value)} disabled={!!confirm} /></label>
      {confirm ? (
        <div className="state state-degraded" role="alertdialog" aria-label="Confirm decision">
          <span className="status-icon" aria-hidden="true">!</span>
          <div>
            <strong>{confirm.decision === "approve" ? `Approve ${runId}?` : `Reject ${runId}?`}</strong>
            <p>{consequence(confirm.decision, runId, plan)}</p>
            <button className="btn small" disabled={decide.isPending} onClick={() => decide.mutate(confirm)}>
              {decide.isPending ? "Sending…" : "Confirm"}</button>{" "}
            <button className="btn btn-quiet small" disabled={decide.isPending} onClick={() => setConfirm(null)}>Cancel</button>
          </div>
        </div>
      ) : (
        <div className="row">
          <button className="btn" onClick={() => ask("approve")}>Approve and create ticket…</button>
          <button className="btn btn-quiet" onClick={() => ask("reject")}>Reject…</button>
        </div>
      )}
      {decide.isError && <ErrorBox error={decide.error} />}
    </div>
  );
}
