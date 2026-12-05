import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";

import { api } from "../../api/client";
import { LineChart } from "../../shared/LineChart";
import { Card, fmt, QueryView, Status } from "../../shared/states";

export function ForecastExplorer() {
  const [params, setParams] = useSearchParams();
  const summary = useQuery({ queryKey: ["forecast-summary"], queryFn: api.forecastSummary });
  const feeder = params.get("feeder") ?? summary.data?.items[0]?.feeder_id ?? "";
  const forecast = useQuery({ queryKey: ["forecast", feeder], queryFn: () => api.forecast(feeder), enabled: Boolean(feeder) });
  const accuracy = useQuery({ queryKey: ["accuracy", feeder], queryFn: () => api.accuracy(feeder), enabled: Boolean(feeder) });

  return (
    <div className="page">
      <header className="page-head">
        <h1>Forecast Explorer</h1>
        <p className="muted">Next 24 hours of load for each feeder, and how accurate recent forecasts were.</p>
      </header>

      <Card title="Expected peaks, next 24 hours">
        <QueryView query={summary} isEmpty={(d) => !d.items.length} empty="No forecasts yet. They appear after the nightly run.">
          {(d) => (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Feeder</th><th className="num">Peak kW</th><th>Peak time</th><th className="num">Energy kWh</th><th /></tr></thead>
                <tbody>{d.items.map((f) => (
                  <tr key={f.feeder_id} className={f.feeder_id === feeder ? "selected" : ""}>
                    <td>{f.feeder_id}</td><td className="num">{fmt.num(f.peak_kw, 1)}</td>
                    <td>{fmt.time(f.peak_ts)}</td><td className="num">{fmt.num(f.energy_kwh)}</td>
                    <td><button className="btn btn-quiet small" onClick={() => setParams({ feeder: f.feeder_id })}>View</button></td>
                  </tr>
                ))}</tbody>
              </table>
              <p className="muted small">Model {d.model_version}</p>
            </div>
          )}
        </QueryView>
      </Card>

      {feeder && (
        <div className="grid-2">
          <Card title={`Predicted load, feeder ${feeder} (kW)`}>
            <QueryView query={forecast} isEmpty={(d) => !d.points.length} empty="No forecast for this feeder.">
              {(d) => (
                <>
                  {d.data_stale && (
                    <p role="status"><Status kind="warning">Data stale</Status>{" "}
                      <span className="small">Last reading for this feeder {fmt.time(d.last_actual)}; the forecast may miss today's shape.</span></p>
                  )}
                  <LineChart unit="kW" label={`Predicted load for feeder ${feeder}, next 24 hours`}
                             points={d.points.map((p) => ({ x: new Date(p.target_ts), y: p.predicted_kw }))}
                             formatX={(x) => fmt.hour(x.toISOString())} />
                  <p className="muted small">Model {d.model_version}</p>
                </>
              )}
            </QueryView>
          </Card>
          <Card title="Recent accuracy">
            <QueryView query={accuracy}>
              {(a) => {
                const naive = (a.baselines["seasonal-naive-7d"] ?? null) as { wape?: number } | null;
                const better = a.wape != null && naive?.wape != null && a.wape < naive.wape;
                return (
                  <dl className="facts">
                    <div><dt>Average error (WAPE), last {a.window}</dt><dd className="big">{fmt.pct(a.wape)}</dd></div>
                    <div><dt>Same hour last week</dt><dd>{fmt.pct(naive?.wape)}</dd></div>
                    <div><dt>Compared with that baseline</dt>
                      <dd>{a.wape == null || naive?.wape == null ? "–" : better
                        ? <Status kind="good">More accurate</Status>
                        : <Status kind="warning">Not better than baseline</Status>}</dd></div>
                  </dl>
                );
              }}
            </QueryView>
          </Card>
        </div>
      )}
    </div>
  );
}
