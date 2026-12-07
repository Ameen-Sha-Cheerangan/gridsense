// Operator Home: one glance across all services. Each card loads on its own, so one service being down
// degrades its card only, never the whole page.
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { api } from "../../api/client";
import type { Role } from "../../api/types";
import { useAuth } from "../../app/auth";
import { Card, fmt, QueryView, Status } from "../../shared/states";
import { STATUS } from "../operations/OperationsConsole";

const can = (role: Role | undefined, allowed: Role[]) => role === "admin" || (role != null && allowed.includes(role));

export function OperatorHome() {
  const { user } = useAuth();
  const role = user?.role;
  return (
    <div className="page">
      <header className="page-head">
        <h1>Good {greeting()}, {user?.username}</h1>
        <p className="muted">What needs attention now. <HealthBadge /></p>
      </header>
      <div className="grid-2">
        {can(role, ["operator"]) && <BriefingCard />}
        {can(role, ["operator"]) && <PendingCard />}
        {can(role, ["operator", "planner"]) && <PeaksCard />}
        {can(role, ["operator"]) && <AnomaliesCard />}
        {role === "engineer" && (
          <Card title="Procedures"><p>Ask the <Link to="/knowledge">Knowledge Assistant</Link> about any procedure or policy.</p></Card>
        )}
      </div>
    </div>
  );
}

/** One chip for the whole system; details are on Platform Health (admin). */
function HealthBadge() {
  const q = useQuery({ queryKey: ["services"], queryFn: api.services, refetchInterval: 30_000 });
  if (q.isPending) return null;
  if (q.isError) return <Status kind="critical">Platform unreachable</Status>;
  const down = q.data.services.filter((s) => s.status !== "up").map((s) => s.service);
  return q.data.overall === "healthy"
    ? <Status kind="good">All services up</Status>
    : <Status kind={q.data.overall === "down" ? "critical" : "warning"}>Degraded: {down.join(", ")}</Status>;
}

function greeting() {
  const h = Number(new Intl.DateTimeFormat("en-GB", { hour: "numeric", hourCycle: "h23", timeZone: "Asia/Kolkata" }).format(new Date()));
  return h < 12 ? "morning" : h < 17 ? "afternoon" : "evening";
}

function BriefingCard() {
  const q = useQuery({ queryKey: ["briefing"], queryFn: api.briefing, refetchInterval: 60_000 });
  return (
    <Card title="Shift briefing">
      <QueryView query={q}>{(b) => <p className="answer">{b.text}</p>}</QueryView>
    </Card>
  );
}

function PendingCard() {
  const q = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: 15_000 });
  return (
    <Card title="Waiting for your decision" action={<Link to="/operations">Open console</Link>}>
      <QueryView query={q} isEmpty={(d) => !d.items.some((r) => r.status === "pending_approval" || r.status === "escalated")}
                 empty="Nothing waiting. New complaints appear here.">
        {(d) => (
          <ul className="plain">
            {d.items.filter((r) => r.status === "pending_approval" || r.status === "escalated")
              .sort((a, b) => (b.priority_score ?? 0) - (a.priority_score ?? 0)).slice(0, 5).map((r) => (
                <li key={r.run_id}><Link to={`/operations?run=${r.run_id}`}>{r.run_id}</Link>{" "}
                  <Status kind={STATUS[r.status].kind}>{STATUS[r.status].label}</Status>
                  <span className="muted small"> priority {fmt.num(r.priority_score, 1)}</span></li>
              ))}
          </ul>
        )}
      </QueryView>
    </Card>
  );
}

function PeaksCard() {
  const q = useQuery({ queryKey: ["forecast-summary"], queryFn: api.forecastSummary });
  return (
    <Card title="Highest expected peaks, next 24 h" action={<Link to="/forecast">Forecasts</Link>}>
      <QueryView query={q} isEmpty={(d) => !d.items.length} empty="No forecasts yet.">
        {(d) => (
          <ul className="plain">
            {[...d.items].sort((a, b) => b.peak_kw - a.peak_kw).slice(0, 4).map((f) => (
              <li key={f.feeder_id}><Link to={`/forecast?feeder=${f.feeder_id}`}>{f.feeder_id}</Link>{" "}
                <strong>{fmt.num(f.peak_kw, 1)} kW</strong> <span className="muted small">at {fmt.hour(f.peak_ts)}</span></li>
            ))}
          </ul>
        )}
      </QueryView>
    </Card>
  );
}

function AnomaliesCard() {
  const q = useQuery({ queryKey: ["anomalies", "", 5], queryFn: () => api.anomalies({ top_k: 5 }) });
  return (
    <Card title="Top meters to inspect" action={<Link to="/anomalies">Inbox</Link>}>
      <QueryView query={q} isEmpty={(d) => !d.items.length} empty="No meters flagged.">
        {(d) => (
          <ol className="plain">
            {d.items.map((a) => (
              <li key={a.meter_id}><Link to={`/anomalies?meter=${a.meter_id}`}>{a.meter_id}</Link>{" "}
                <span className="muted small">{a.reasons[0] ?? ""}</span></li>
            ))}
          </ol>
        )}
      </QueryView>
    </Card>
  );
}
