// Single-series line chart: 2px line, recessive grid, crosshair + tooltip on hover, table view toggle.
// One series, so no legend box: the card title names it.
import { useId, useMemo, useState } from "react";

export interface Point { x: Date; y: number }

const W = 720, H = 260, M = { t: 16, r: 16, b: 28, l: 48 };

function niceTicks(min: number, max: number, count = 4): number[] {
  const span = max - min || 1;
  const step0 = span / count;
  const mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= count) ?? step0;
  const out: number[] = [];
  for (let v = Math.ceil(min / step) * step; v <= max + 1e-9; v += step) out.push(+v.toFixed(6));
  return out;
}

export function LineChart({ points, unit, label, formatX }: {
  points: Point[]; unit: string; label: string; formatX: (d: Date) => string;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  const titleId = useId();

  const geo = useMemo(() => {
    const ys = points.map((p) => p.y);
    const lo = Math.min(0, ...ys), hi = Math.max(...ys) * 1.1 || 1;
    const t0 = points[0]?.x.getTime() ?? 0, t1 = points.at(-1)?.x.getTime() ?? 1;
    const sx = (t: number) => M.l + ((t - t0) / (t1 - t0 || 1)) * (W - M.l - M.r);
    const sy = (v: number) => H - M.b - ((v - lo) / (hi - lo)) * (H - M.t - M.b);
    const path = points.map((p, i) => `${i ? "L" : "M"}${sx(p.x.getTime()).toFixed(1)},${sy(p.y).toFixed(1)}`).join("");
    return { sx, sy, path, yTicks: niceTicks(lo, hi), xs: points.map((p) => sx(p.x.getTime())) };
  }, [points]);

  if (!points.length) return null;
  const every = Math.max(1, Math.ceil(points.length / 6));

  function onMove(e: React.PointerEvent<SVGRectElement>) {
    const box = e.currentTarget.getBoundingClientRect();
    const x = ((e.clientX - box.left) / box.width) * (W - M.l - M.r) + M.l;
    let best = 0;
    geo.xs.forEach((px, i) => { if (Math.abs(px - x) < Math.abs(geo.xs[best] - x)) best = i; });
    setHover(best);
  }

  const hp = hover == null ? null : points[hover];
  return (
    <figure className="chart" aria-labelledby={titleId}>
      <figcaption id={titleId} className="sr-only">{label}</figcaption>
      <div className="chart-tools">
        <button className="btn btn-quiet small" onClick={() => setTable((t) => !t)} aria-pressed={table}>
          {table ? "Show chart" : "Show table"}
        </button>
      </div>
      {table ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Time</th><th className="num">{unit}</th></tr></thead>
            <tbody>{points.map((p) => (
              <tr key={p.x.toISOString()}><td>{formatX(p.x)}</td><td className="num">{p.y.toFixed(1)}</td></tr>
            ))}</tbody>
          </table>
        </div>
      ) : (
        <div className="chart-box">
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label}>
            {geo.yTicks.map((t) => (
              <g key={t}>
                <line className="grid" x1={M.l} x2={W - M.r} y1={geo.sy(t)} y2={geo.sy(t)} />
                <text className="axis" x={M.l - 8} y={geo.sy(t)} dy="0.32em" textAnchor="end">{t}</text>
              </g>
            ))}
            {points.map((p, i) => i % every === 0 && (
              <text key={i} className="axis" x={geo.xs[i]} y={H - 8} textAnchor="middle">{formatX(p.x)}</text>
            ))}
            <text className="axis" x={M.l} y={10}>{unit}</text>
            <path className="series" d={geo.path} />
            {hp && hover != null && (
              <g>
                <line className="crosshair" x1={geo.xs[hover]} x2={geo.xs[hover]} y1={M.t} y2={H - M.b} />
                <circle className="dot" cx={geo.xs[hover]} cy={geo.sy(hp.y)} r={5} />
              </g>
            )}
            <rect x={M.l} y={0} width={W - M.l - M.r} height={H} fill="transparent"
                  onPointerMove={onMove} onPointerLeave={() => setHover(null)} />
          </svg>
          {hp && hover != null && (
            <div className="tooltip" style={{ left: `${(geo.xs[hover] / W) * 100}%` }}>
              <span className="muted">{formatX(hp.x)}</span>
              <strong>{hp.y.toFixed(1)} {unit}</strong>
            </div>
          )}
        </div>
      )}
    </figure>
  );
}
