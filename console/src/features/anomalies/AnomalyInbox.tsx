import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../../api/client";
import type { AnomalyDetail, Outcome } from "../../api/types";
import { useAuth } from "../../app/auth";
import { Card, ErrorBox, fmt, QueryView, Status } from "../../shared/states";

const OUTCOMES: { value: Outcome; label: string }[] = [
  { value: "confirmed", label: "Problem confirmed" },
  { value: "no_issue", label: "No issue found" },
  { value: "false_positive", label: "False alarm" },
  { value: "access_denied", label: "Could not access meter" },
];

export function AnomalyInbox() {
  const [params, setParams] = useSearchParams();
  const [feeder, setFeeder] = useState(params.get("feeder") ?? "");
  const [topK, setTopK] = useState(20);
  const selected = params.get("meter");
  const list = useQuery({ queryKey: ["anomalies", feeder, topK], queryFn: () => api.anomalies({ feeder_id: feeder || undefined, top_k: topK }) });

  return (
    <div className="page">
      <header className="page-head">
        <h1>Anomaly Inbox</h1>
        <p className="muted">Meters ranked by how unusual their usage is. Inspect from the top; record what you find.</p>
      </header>
      <div className="filters" role="group" aria-label="Filters">
        <label>Feeder <input value={feeder} placeholder="All, e.g. F03" onChange={(e) => setFeeder(e.target.value.toUpperCase())} size={8} /></label>
        <label>Show top <select value={topK} onChange={(e) => setTopK(Number(e.target.value))}>
          {[10, 20, 50, 100].map((k) => <option key={k} value={k}>{k}</option>)}
        </select></label>
      </div>
      <div className="grid-2 wide-left">
        <Card title="Suspicious meters">
          <QueryView query={list} label="Scoring meters" isEmpty={(d) => !d.items.length} empty="No meters to inspect for this filter.">
            {(d) => (
              <>
                <ol className="ranked">
                  {d.items.map((a) => (
                    <li key={a.meter_id}>
                      <button className={`row-btn ${selected === a.meter_id ? "active" : ""}`}
                              onClick={() => setParams({ meter: a.meter_id })}>
                        <span className="rank">{a.rank}</span>
                        <span className="grow"><strong>{a.meter_id}</strong>
                          <span className="muted small block">{a.reasons.slice(0, 2).join(" · ") || "Unusual overall pattern"}</span></span>
                        <span className="score" title="Score from 0 to 1">{a.score.toFixed(2)}</span>
                      </button>
                    </li>
                  ))}
                </ol>
                <p className="muted small">Model {d.model_version}</p>
              </>
            )}
          </QueryView>
        </Card>
        {selected ? <MeterDetail meterId={selected} /> : (
          <Card title="Meter detail"><p className="muted">Pick a meter to see its usage and record an inspection.</p></Card>
        )}
      </div>
    </div>
  );
}

function MeterDetail({ meterId }: { meterId: string }) {
  const detail = useQuery({ queryKey: ["anomaly", meterId], queryFn: () => api.anomaly(meterId) });
  return (
    <Card title={`Meter ${meterId}`}>
      <QueryView query={detail}>
        {(d) => (
          <>
            <dl className="facts">
              <div><dt>Feeder</dt><dd>{d.feeder_id}</dd></div>
              <div><dt>Category</dt><dd>{d.category}</dd></div>
              <div><dt>Average daily use</dt><dd>{fmt.num(d.features.mean_daily_kwh, 1)} kWh</dd></div>
              <div><dt>Similar meters</dt><dd>{fmt.num(d.features.peer_mean_daily_kwh, 1)} kWh</dd></div>
            </dl>
            <UsageBars d={d} />
            <FeedbackForm key={meterId} meterId={meterId} />
          </>
        )}
      </QueryView>
    </Card>
  );
}

/** Daily use against the peer level: bars for this meter, a reference line for similar meters. */
function UsageBars({ d }: { d: AnomalyDetail }) {
  const days = d.history_kwh.length;
  if (!days) return null;
  const peer = d.peer_band_kwh.length ? d.peer_band_kwh.reduce((a, b) => a + b, 0) / d.peer_band_kwh.length : null;
  const max = Math.max(...d.history_kwh, peer ?? 0, 1);
  const W = 300, H = 80, bw = W / days;
  return (
    <figure className="mini">
      <figcaption className="small muted">Daily kWh, last {days} days{peer != null && " · line = similar meters"}</figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`Daily use of ${d.meter_id} over ${days} days`}>
        {d.history_kwh.map((v, i) => {
          const h = (v / max) * (H - 4);
          return <rect key={i} className="bar" x={i * bw + 1} y={H - h} width={Math.max(bw - 2, 1)} height={h} rx={Math.min(2, bw / 4)}>
            <title>{`Day ${i + 1}: ${v.toFixed(1)} kWh`}</title></rect>;
        })}
        {peer != null && <line className="ref" x1={0} x2={W} y1={H - (peer / max) * (H - 4)} y2={H - (peer / max) * (H - 4)} />}
      </svg>
    </figure>
  );
}

function FeedbackForm({ meterId }: { meterId: string }) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [outcome, setOutcome] = useState<Outcome>("confirmed");
  const [notes, setNotes] = useState("");
  const [confirm, setConfirm] = useState(false);
  const save = useMutation({
    mutationFn: () => api.feedback(meterId, { outcome, inspector: user?.username, notes: notes || undefined }),
    onSuccess: () => { setConfirm(false); setNotes(""); qc.invalidateQueries({ queryKey: ["anomalies"] }); },
  });
  const label = OUTCOMES.find((o) => o.value === outcome)?.label;
  return (
    <form className="form" onSubmit={(e) => { e.preventDefault(); save.reset(); setConfirm(true); }}>
      <h3>Record inspection</h3>
      <fieldset className="radios" disabled={confirm}>
        <legend className="sr-only">Outcome</legend>
        {OUTCOMES.map((o) => (
          <label key={o.value}><input type="radio" name="outcome" value={o.value} checked={outcome === o.value}
                                     onChange={() => setOutcome(o.value)} /> {o.label}</label>
        ))}
      </fieldset>
      <label>Notes <textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={2} disabled={confirm} /></label>
      {confirm ? (
        <div className="state state-degraded" role="alertdialog" aria-label="Confirm inspection outcome">
          <span className="status-icon" aria-hidden="true">!</span>
          <div>
            <strong>Record "{label}" for meter {meterId}?</strong>
            <p>It is saved under your name and becomes a training label for the next anomaly model.</p>
            <button type="button" className="btn small" disabled={save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? "Saving…" : "Confirm"}</button>{" "}
            <button type="button" className="btn btn-quiet small" disabled={save.isPending} onClick={() => setConfirm(false)}>Cancel</button>
          </div>
        </div>
      ) : (
        <button className="btn">Save outcome…</button>
      )}
      {save.isError && <ErrorBox error={save.error} />}
      {save.isSuccess && <p><Status kind="good">Saved as {save.data.inspection_id}</Status> It becomes a training label.</p>}
    </form>
  );
}
