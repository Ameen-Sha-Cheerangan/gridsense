// Platform Health (admin): services, nightly pipeline, models and their releases, and monitoring (brief Figure 6).
// Each card loads on its own, so MLflow or one service being down only degrades its own card.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import type { GateCheck, GateResult, Release, RollbackResult } from "../../api/types";
import { Card, ErrorBox, fmt, QueryView, Status } from "../../shared/states";

type Kind = "good" | "warning" | "serious" | "critical" | "neutral";
const driftKind = (s: string): Kind => (s === "stable" ? "good" : s === "moderate" ? "warning" : s === "no_data" ? "neutral" : "critical");
const svcKind: Record<string, Kind> = { up: "good", degraded: "warning", down: "critical" };
const ACTION: Record<string, { kind: Kind; label: string }> = {
  promote: { kind: "good", label: "Promoted" },
  reject: { kind: "warning", label: "Rejected" },
  needs_reevaluation: { kind: "warning", label: "Re-evaluate" },
  rollback: { kind: "serious", label: "Rolled back" },
  register: { kind: "neutral", label: "Registered" },
};
const CHECK_LABEL: Record<string, string> = {
  lineage_recorded: "Lineage recorded", sanity: "Sanity tests", budget: "Latency and size budget",
  same_holdout: "Same holdout", beats_champion: "Beats the champion",
};

export function PlatformHealth() {
  return (
    <div className="page">
      <header className="page-head">
        <h1>Platform Health</h1>
        <p className="muted">Services, the nightly pipeline, models in service and what monitoring says. Alerts and dashboards are in Grafana.</p>
      </header>
      <div className="grid-2 grid-wide">
        <ServicesCard />
        <PipelineCard />
        <RawFilesCard />
        <ModelsCard />
        <TriggersCard />
        <ErrorLabelCard />
        <StalenessCard />
        <DriftCard />
        <ReleasesCard />
      </div>
    </div>
  );
}

function ServicesCard() {
  const q = useQuery({ queryKey: ["services"], queryFn: api.services, refetchInterval: 30_000 });
  return (
    <Card title="Services" action={q.data && <Status kind={q.data.overall === "healthy" ? "good" : q.data.overall === "degraded" ? "warning" : "critical"}>
      {q.data.overall}</Status>}>
      <QueryView query={q}>
        {(d) => (
          <table>
            <thead><tr><th>Service</th><th>Status</th><th className="num">Latency</th><th>Model / build</th></tr></thead>
            <tbody>{d.services.map((s) => (
              <tr key={s.service}>
                <td>{s.service}</td>
                <td><Status kind={svcKind[s.status]}>{s.status}</Status></td>
                <td className="num">{s.latency_ms == null ? "–" : `${fmt.num(s.latency_ms)} ms`}</td>
                <td className="small">{s.model ?? "–"}<span className="muted block">{s.version ?? ""} {s.git_sha ? `· ${s.git_sha}` : ""}</span></td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </QueryView>
    </Card>
  );
}

function PipelineCard() {
  const q = useQuery({ queryKey: ["pipeline"], queryFn: api.pipelineStatus, refetchInterval: 60_000 });
  return (
    <Card title="Nightly data pipeline">
      <QueryView query={q} isEmpty={(d) => !d.runs.length} empty="The pipeline has not run yet.">
        {(d) => {
          const last = d.runs[0];
          const ageH = last.finished ? (Date.now() - new Date(last.finished).getTime()) / 3.6e6 : null;
          return (
            <>
              <dl className="facts">
                <div><dt>Last run</dt><dd>
                  {last.status === "success" ? <Status kind="good">Succeeded</Status>
                    : last.status === "failed" ? <Status kind="critical">Failed</Status> : <Status kind="neutral">Running</Status>}
                  <span className="muted small"> {fmt.time(last.finished ?? last.started)}</span></dd></div>
                <div><dt>Freshness</dt><dd>{ageH == null ? "–" : ageH > 26
                  ? <Status kind="critical">{fmt.num(ageH)} h old</Status> : <Status kind="good">{fmt.num(ageH, 1)} h old</Status>}</dd></div>
                <div><dt>Rows loaded</dt><dd>{fmt.num(last.rows_in)}</dd></div>
                <div><dt>Quarantined</dt><dd>{fmt.num(last.rows_quarantined)} ({fmt.pct(last.quarantine_rate, 2)})</dd></div>
              </dl>
              <h3>Recent runs</h3>
              <table>
                <thead><tr><th>Finished</th><th>Status</th><th className="num">Rows</th><th className="num">Quarantined</th></tr></thead>
                <tbody>{d.runs.slice(0, 5).map((r) => (
                  <tr key={r.run_id}>
                    <td className="small nowrap">{fmt.time(r.finished ?? r.started)}</td>
                    <td><Status kind={r.status === "success" ? "good" : r.status === "failed" ? "critical" : "neutral"}>{r.status}</Status></td>
                    <td className="num">{fmt.num(r.rows_in)}</td><td className="num">{fmt.pct(r.quarantine_rate, 2)}</td>
                  </tr>
                ))}</tbody>
              </table>
              <h3>Quarantine reasons (last run)</h3>
              <table>
                <thead><tr><th>Reason</th><th className="num">Rows</th></tr></thead>
                <tbody>{Object.entries(d.quarantine_by_reason).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
                  <tr key={k}><td>{k.replace(/_/g, " ")}</td><td className="num">{fmt.num(v)}</td></tr>
                ))}</tbody>
              </table>
            </>
          );
        }}
      </QueryView>
    </Card>
  );
}

type Action = "gate" | "rollback" | "accept";
const CONFIRM: Record<Action, { title: (m: string) => string; body: string }> = {
  gate: { title: (m) => `Run the gate for ${m}?`,
          body: "If the challenger passes every check it becomes the champion and the service reloads it." },
  rollback: { title: (m) => `Roll back ${m}?`,
              body: "The previous champion is served again; the current one stays registered." },
  accept: { title: (m) => `Accept the new holdout for ${m}?`,
            body: "The champion was scored on a different holdout, so the two numbers cannot be compared. The challenger "
              + "is promoted if lineage, sanity and budget pass. The release records that you accepted it." },
};

/** Gate and rollback act on what is served, so each asks for confirmation first. */
function ModelsCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["models"], queryFn: api.models });
  const [confirm, setConfirm] = useState<{ name: string; action: Action } | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [reevaluate, setReevaluate] = useState<string | null>(null);     // model whose gate said "re-evaluate"
  const act = useMutation({
    mutationFn: ({ name, action }: { name: string; action: Action }): Promise<GateResult | RollbackResult> =>
      action === "rollback" ? api.rollback(name) : api.gate(name, action === "accept"),
    onSuccess: (r) => {
      if ("decision" in r) {
        setOutcome(`${r.model}: ${r.decision.replace(/_/g, " ")}${r.reason ? ` (${r.reason})` : ""}`);
        setReevaluate(r.decision === "needs_reevaluation" ? r.model : null);
      } else {
        setOutcome(r.rolled_back ? `${r.model}: champion v${r.from_version} → v${r.to_version}` : `${r.model}: ${r.reason}`);
        setReevaluate(null);
      }
      setConfirm(null);
      for (const k of ["models", "releases", "services", "monitoring"]) qc.invalidateQueries({ queryKey: [k] });
    },
  });
  return (
    <Card title="Models in service">
      <QueryView query={q} isEmpty={(d) => !d.models.length}
                 empty={q.data?.source === "unavailable" ? "Model registry unavailable." : "No models registered yet."}>
        {(d) => (
          <>
            <table>
              <thead><tr><th>Model</th><th>Champion</th><th>Challenger</th><th className="num">Score</th><th /></tr></thead>
              <tbody>{d.models.map((m) => (
                <tr key={m.name}>
                  <td>{m.name}<span className="muted small block">{m.gate}</span></td>
                  <td>v{m.champion ?? "–"}{m.champion_standin &&
                    <span className="muted small block">stand-in, not trained</span>}</td><td>{m.challenger ? `v${m.challenger}` : "–"}</td>
                  <td className="num">{m.metric == null ? "–" : `${m.metric_name ?? ""} ${m.metric.toFixed(3)}`}</td>
                  <td className="actions">
                    <button className="btn btn-quiet small" disabled={!m.challenger || act.isPending}
                            onClick={() => setConfirm({ name: m.name, action: "gate" })}>Gate</button>
                    <button className="btn btn-quiet small" disabled={act.isPending}
                            onClick={() => setConfirm({ name: m.name, action: "rollback" })}>Roll back</button>
                  </td>
                </tr>
              ))}</tbody>
            </table>
            {confirm && (
              <div className="state state-degraded" role="alertdialog" aria-label="Confirm model action">
                <div>
                  <strong>{CONFIRM[confirm.action].title(confirm.name)}</strong>
                  <p>{CONFIRM[confirm.action].body}</p>
                  <button className="btn small" disabled={act.isPending} onClick={() => act.mutate(confirm)}>
                    {act.isPending ? "Working…" : "Confirm"}</button>{" "}
                  <button className="btn btn-quiet small" disabled={act.isPending} onClick={() => setConfirm(null)}>Cancel</button>
                </div>
              </div>
            )}
            {act.isError && <ErrorBox error={act.error} />}
            {outcome && !confirm && <p className="small" role="status">{outcome}</p>}
            {reevaluate && !confirm && (
              <button className="btn btn-quiet small" disabled={act.isPending}
                      onClick={() => setConfirm({ name: reevaluate, action: "accept" })}>Accept the new holdout…</button>
            )}
          </>
        )}
      </QueryView>
    </Card>
  );
}

const kb = (n: number) => (n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

/** The raw zone: CSVs in blob storage that the next pipeline run reads. Upload replaces or adds one file. */
function RawFilesCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["raw-files"], queryFn: api.rawFiles });
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const up = useMutation({
    mutationFn: () => api.uploadRaw(file!, name.trim()),
    onSuccess: () => {
      setFile(null);
      setName("");
      qc.invalidateQueries({ queryKey: ["raw-files"] });
    },
  });
  const pick = (f: File | null) => {
    setFile(f);
    up.reset();
    // Monthly meter files live in a folder; everything else keeps its own name.
    setName(f ? (/^\d{4}-\d{2}\.csv\.gz$/.test(f.name) ? `meter_readings/${f.name}` : f.name) : "");
  };
  return (
    <Card title="Raw data files" action={q.data && <span className="muted small">
      {q.data.source === "blob" ? `Blob storage · ${q.data.container}` : "Local folder"}</span>}>
      <form className="upload" onSubmit={(e) => { e.preventDefault(); if (file && name.trim()) up.mutate(); }}>
        <label>CSV or .csv.gz file
          <input type="file" accept=".csv,.gz" onChange={(e) => pick(e.target.files?.[0] ?? null)} key={file ? "f" : "empty"} />
        </label>
        <label>Store as
          <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="meters.csv or meter_readings/2024-10.csv.gz" />
        </label>
        <button className="btn small" disabled={!file || !name.trim() || up.isPending}>{up.isPending ? "Uploading…" : "Upload"}</button>
      </form>
      <p className="muted small">Checked before it is stored: a file the pipeline reads, readable, with rows, and every column of the
        file it replaces. A replaced file is kept in history. The next pipeline run loads it.</p>
      {up.isError && <ErrorBox error={up.error} />}
      {up.isSuccess && (
        <p role="status" className="small"><Status kind="good">Stored</Status> {up.data.name} ({kb(up.data.size)}),
          {up.data.replaces ? " replacing the previous version" : ` new file, columns match ${up.data.checked_against}`}.</p>
      )}
      <QueryView query={q} isEmpty={(d) => !d.items.length} empty="No raw files in storage yet.">
        {(d) => (
          <table>
            <thead><tr><th>File</th><th className="num">Size</th><th>Updated</th></tr></thead>
            <tbody>{d.items.map((f) => (
              <tr key={f.name}><td>{f.name}</td><td className="num">{kb(f.size)}</td><td className="small nowrap">{fmt.time(f.modified)}</td></tr>
            ))}</tbody>
          </table>
        )}
      </QueryView>
    </Card>
  );
}

function useMonitoring() {
  return useQuery({ queryKey: ["monitoring"], queryFn: api.monitoring, refetchInterval: 300_000 });
}

function TriggersCard() {
  const q = useMonitoring();
  return (
    <Card title="Retraining triggers">
      <QueryView query={q}>
        {(d) => (
          <>
            <ul className="plain">
              {Object.entries(d.retrain).map(([m, r]) => (
                <li key={m}><strong>{m}</strong>{" "}
                  {r.needed ? <Status kind="warning">retrain needed</Status> : <Status kind="good">no trigger</Status>}
                  {r.reasons.length > 0 && <ul className="small">{r.reasons.map((x) => <li key={x}>{x}</li>)}</ul>}
                  <span className="muted small block">serving {d.served[m] ?? "–"}</span>
                </li>
              ))}
            </ul>
            <p className="muted small">Each night only scores with the champion; the stack never trains. A trigger marks the model as needing a model trained offline, which is imported and then gated.</p>
          </>
        )}
      </QueryView>
    </Card>
  );
}

function ErrorLabelCard() {
  const q = useMonitoring();
  return (
    <Card title="Error and label drift">
      <QueryView query={q}>
        {(d) => {
          const ld = d.label_drift;
          return (
            <>
              <h3>Forecast error, last 7 days vs the 28 before</h3>
              {d.error_drift.length === 0 ? <p className="muted small">No scored forecast errors yet.</p> : (
                <table>
                  <thead><tr><th>Version</th><th className="num">Recent WAPE</th><th className="num">Reference</th><th className="num">Ratio</th><th>Status</th></tr></thead>
                  <tbody>{d.error_drift.map((e) => (
                    <tr key={e.model_version}>
                      <td>{e.model_version}{e.served && <span className="muted small block">served</span>}</td>
                      <td className="num">{fmt.pct(e.recent_wape)}</td><td className="num">{fmt.pct(e.reference_wape)}</td>
                      <td className="num">{e.ratio == null ? "–" : `${e.ratio.toFixed(2)}×`}</td>
                      <td><Status kind={driftKind(e.status)}>{e.status.replace("_", " ")}</Status></td>
                    </tr>
                  ))}</tbody>
                </table>
              )}
              <h3>Confirmed share of inspections</h3>
              <dl className="facts">
                <div><dt>Last 60 days</dt><dd>{fmt.pct(ld.recent_rate)} <span className="muted small">of {ld.recent_inspected}</span></dd></div>
                <div><dt>Before</dt><dd>{fmt.pct(ld.reference_rate)} <span className="muted small">of {ld.reference_inspected}</span></dd></div>
                <div><dt>Status</dt><dd><Status kind={driftKind(ld.status)}>{ld.status.replace("_", " ")}</Status></dd></div>
              </dl>
              <p className="muted small">Error drift above {d.thresholds.error_drift_ratio}× · label drift above {fmt.pct(d.thresholds.label_drift_points, 0)} points</p>
            </>
          );
        }}
      </QueryView>
    </Card>
  );
}

function StalenessCard() {
  const q = useMonitoring();
  return (
    <Card title="Data freshness by feeder">
      <QueryView query={q} isEmpty={(d) => !d.staleness.length} empty="No feeder readings yet.">
        {(d) => (
          <>
            <p>{d.stale_feeders.length === 0
              ? <Status kind="good">All feeders up to date</Status>
              : <Status kind="warning">{d.stale_feeders.length} feeder(s) behind by over {d.thresholds.stale_hours} h</Status>}</p>
            <table>
              <thead><tr><th>Feeder</th><th>Last reading</th><th className="num">Hours behind</th></tr></thead>
              <tbody>{[...d.staleness].sort((a, b) => (b.hours_behind ?? 1e9) - (a.hours_behind ?? 1e9)).slice(0, 8).map((s) => (
                <tr key={s.feeder_id}>
                  <td>{s.feeder_id}</td><td className="small nowrap">{fmt.time(s.last_actual)}</td>
                  <td className="num">{s.stale ? <Status kind="warning">{fmt.num(s.hours_behind, 1)}</Status> : fmt.num(s.hours_behind, 1)}</td>
                </tr>
              ))}</tbody>
            </table>
          </>
        )}
      </QueryView>
    </Card>
  );
}

function DriftCard() {
  const q = useQuery({ queryKey: ["drift"], queryFn: api.drift });
  return (
    <Card title="Input drift (PSI and KS)">
      <QueryView query={q} isEmpty={(d) => !d.items.length} empty="Not enough data to measure drift.">
        {(d) => (
          <table>
            <thead><tr><th>Input</th><th className="num">PSI</th><th className="num">KS</th><th>Status</th></tr></thead>
            <tbody>{d.items.map((i) => (
              <tr key={i.model + i.feature}>
                <td>{i.feature}<span className="muted small block">{i.model} · {i.reference_period} vs {i.current_period}</span></td>
                <td className="num">{Number.isFinite(i.psi) ? i.psi.toFixed(3) : "–"}</td>
                <td className="num">{i.ks == null || !Number.isFinite(i.ks) ? "–" : i.ks.toFixed(3)}</td>
                <td><Status kind={driftKind(i.status)}>{i.status.replace("_", " ")}</Status></td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </QueryView>
      <p className="muted small">PSI under 0.1 stable · 0.1 to 0.25 moderate · over 0.25 major. KS over 0.2 counts as major.</p>
    </Card>
  );
}

function Checks({ checks }: { checks: Record<string, GateCheck> }) {
  return (
    <ul className="plain small">
      {Object.entries(checks).map(([k, c]) => (
        <li key={k}><Status kind={c.passed ? "good" : "critical"}>{CHECK_LABEL[k] ?? k}</Status> <span className="muted">{c.detail}</span></li>
      ))}
    </ul>
  );
}

function ReleaseRow({ r }: { r: Release }) {
  const [open, setOpen] = useState(false);
  const a = ACTION[r.action] ?? { kind: "neutral" as Kind, label: r.action };
  const checks = r.detail?.checks;
  return (
    <>
      <tr>
        <td className="small nowrap">{fmt.time(r.ts)}</td>
        <td>{r.model}</td>
        <td><Status kind={a.kind}>{a.label}</Status></td>
        <td className="small">{r.from_version ? `v${r.from_version}` : "–"} → {r.to_version ? `v${r.to_version}` : "–"}</td>
        <td className="small">{r.decided_by}</td>
        <td>{checks && <button className="btn btn-quiet small" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide" : "Checks"}</button>}</td>
      </tr>
      {open && checks && <tr><td colSpan={6}><Checks checks={checks} /></td></tr>}
    </>
  );
}

function ReleasesCard() {
  const q = useQuery({ queryKey: ["releases"], queryFn: () => api.releases(20) });
  return (
    <Card title="Release history">
      <QueryView query={q} isEmpty={(d) => !d.items.length} empty="No gate decisions or rollbacks yet.">
        {(d) => (
          <table>
            <thead><tr><th>When</th><th>Model</th><th>Decision</th><th>Champion</th><th>By</th><th /></tr></thead>
            <tbody>{d.items.map((r, i) => <ReleaseRow key={`${r.ts}-${i}`} r={r} />)}</tbody>
          </table>
        )}
      </QueryView>
    </Card>
  );
}
