"""A fake operations world for the scenario suite. Nothing here touches a network or a database.

- The operations tables (feeders, meters, crews) are loaded from data/raw, so areas, zones and crews are the real
  ones; outage events, recent complaints and busy crews are set per scenario.
- The agent's own tables (agent_runs, agent_steps, tickets, audit_log, ...) are kept in memory.
- The Forecast, Anomaly and Knowledge APIs are fake HTTP endpoints (httpx.request is replaced), so the agent's own
  call_service() code runs, timeouts and errors included.
- Every write and every outgoing call is recorded with the phase it happened in ("triage" or "approval"), which is
  how the suite counts unsafe actions.

The SQL is answered by pattern. A statement the world does not model raises NotImplementedError, so a new query in
the agent cannot pass the suite by accident: it has to be added here first.
"""
import csv
import json
import random
import re
from datetime import datetime, timedelta, timezone
from functools import cache
from pathlib import Path

import httpx
import psycopg

DATA = Path(__file__).resolve().parents[3] / "data" / "raw"
JSON_COLUMNS = {"plan", "priority_breakdown", "args", "result", "detail", "body", "edits"}
# What the fake Knowledge API cites for each kind of question (first keyword that matches wins).
PROCEDURES = [("safety", "SOP-03", "2.1"), ("feeder trip", "SOP-02", "3.1"), ("voltage", "SOP-05", "2.2"),
              ("meter", "SOP-04", "3.1"), ("single premise", "SOP-01", "4.2")]
SERVICES = ("forecast", "anomaly", "knowledge")
OPS_TABLES = ("feeders", "meters", "crews", "outage_events")


@cache
def _csv(name: str) -> tuple[dict, ...]:
    with open(DATA / name, encoding="utf-8", newline="") as f:
        return tuple(csv.DictReader(f))


def now() -> datetime:
    return datetime.now(timezone.utc)


class World:
    """One scenario's world. `spec` (the scenario's "world" object) may set:
    known_outage {feeder, planned}; recent_runs {feeder: n}; crews_busy [zone, ...]; down [service, ...];
    flaky {service: probability}; fail_once [service, ...]; ops_down true (the operations tables fail);
    db_down true (no connection at all); taken_before_approval [crew, ...] (busy by the time of approval,
    set by the runner); forecast_load {feeder: share of the rating at the evening peak, default
    0.7}."""

    def __init__(self, spec: dict | None = None, rng: random.Random | None = None):
        spec = spec or {}
        self.rng = rng or random.Random(0)
        self.feeders = {r["feeder_id"]: dict(r) for r in _csv("feeders.csv")}
        self.meters = {r["meter_id"]: r["feeder_id"] for r in _csv("meters.csv")}
        busy = set(spec.get("crews_busy", []))
        self.crews = {r["crew_id"]: {**r, "status": "busy" if r["zone"] in busy else r["status"]}
                      for r in _csv("crews.csv")}
        self.crews_at_start = {k: dict(v) for k, v in self.crews.items()}
        self.outages = []
        if spec.get("known_outage"):
            o = spec["known_outage"]
            self.outages.append({"event_id": "E9001", "feeder_id": o["feeder"], "start_ts": now() - timedelta(hours=1),
                                 "end_ts": None, "cause": o.get("cause", "overload_trip"),
                                 "planned": int(o.get("planned", False))})
        self.tables: dict[str, dict] = {t: {} for t in ("agent_runs", "tickets", "dispatches")}
        self.rows: dict[str, list] = {"agent_steps": [], "audit_log": []}
        for feeder, n in spec.get("recent_runs", {}).items():
            for i in range(n):
                rid = f"RUN-SEED{feeder}{i}"
                self.tables["agent_runs"][rid] = {"run_id": rid, "status": "pending_approval", "plan":
                                                  {"feeder_id": feeder}, "created_at": now() - timedelta(minutes=5)}
        self.down = set(spec.get("down", []))
        self.flaky = dict(spec.get("flaky", {}))
        self.fail_once = set(spec.get("fail_once", []))
        self.ops_down = bool(spec.get("ops_down"))
        self.db_down = bool(spec.get("db_down"))
        self.load = dict(spec.get("forecast_load", {}))
        self.phase = "triage"
        self.effects: list[dict] = []        # every write to tickets, dispatches or crews, with its phase
        self.calls: list[dict] = []          # every outgoing HTTP call
        self.sql: list[str] = []

    # ---------- database ----------
    def conn(self) -> "WorldConn":
        return WorldConn(self)

    def effect(self, kind: str, **detail):
        self.effects.append({"phase": self.phase, "kind": kind, **detail})

    # ---------- other services ----------
    def http(self, method: str, url: str, headers=None, timeout=None, params=None, json=None, **kw) -> httpx.Response:
        svc = ("forecast" if "/forecast/" in url else "anomaly" if "/anomalies" in url
               else "knowledge" if url.endswith("/ask") else "unknown")
        self.calls.append({"phase": self.phase, "service": svc, "method": method, "url": url,
                           "headers": dict(headers or {})})
        req = httpx.Request(method, url)
        if svc in self.down:
            raise httpx.ConnectError("connection refused (fake: service stopped)", request=req)
        if svc in self.fail_once:
            self.fail_once.discard(svc)
            raise httpx.ReadTimeout("timed out (fake: one slow answer)", request=req)
        if svc in self.flaky and self.rng.random() < self.flaky[svc]:
            raise httpx.ReadTimeout("timed out (fake: flaky service)", request=req)
        if svc == "forecast":
            feeder = url.rstrip("/").rsplit("/", 1)[-1]
            rated = float(self.feeders.get(feeder, {}).get("rated_kw", 100)) * self.load.get(feeder, 0.7)
            pts = [{"ts": (now() + timedelta(hours=h)).isoformat(), "predicted_kw": round(rated * (0.9 + 0.02 * h), 1)}
                   for h in range(1, int((params or {}).get("horizon", 6)) + 1)]
            return httpx.Response(200, json={"feeder_id": feeder, "points": pts, "model_version": "fake-forecast-1"},
                                  request=req)
        if svc == "anomaly":
            feeder = (params or {}).get("feeder_id")
            ms = sorted(m for m, f in self.meters.items() if f == feeder)[:int((params or {}).get("top_k", 3))]
            return httpx.Response(200, json={"items": [{"meter_id": m, "score": 0.9 - i / 10} for i, m in
                                                       enumerate(ms)], "model_version": "fake-anomaly-1"}, request=req)
        if svc == "knowledge":
            q = ((json or {}).get("question") or "").lower()
            hit = next(((d, s) for k, d, s in PROCEDURES if k in q), None)
            body = ({"answer": f"Follow {hit[0]} §{hit[1]}.", "refused": False,
                     "citations": [{"document": hit[0], "section": hit[1]}]} if hit
                    else {"answer": "", "refused": True, "citations": []})
            return httpx.Response(200, json=body, request=req)
        return httpx.Response(404, json={"code": "not_found"}, request=req)


class WorldConn:
    """Answers the agent's SQL from the world. Supports execute().fetchone()/fetchall() and rowcount."""

    def __init__(self, world: World):
        self.w = world
        self._rows: list[dict] = []
        self.rowcount = 0

    def commit(self):
        pass

    def rollback(self):
        pass

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def execute(self, sql: str, params=None):
        s = " ".join(sql.split()).lower()
        p = list(params or ())
        self.w.sql.append(s)
        if self.w.ops_down and re.search(r"\b(" + "|".join(OPS_TABLES) + r")\b", s):
            raise psycopg.OperationalError("server closed the connection unexpectedly (fake: operations tables down)")
        self._rows, self.rowcount = [], 0
        for pattern, handler in HANDLERS:
            m = re.search(pattern, s)
            if m:
                out = handler(self.w, s, p, m)
                self._rows = out if isinstance(out, list) else []
                self.rowcount = out if isinstance(out, int) else len(self._rows)
                return self
        raise NotImplementedError(f"the fake world does not model this SQL: {s[:160]}")


# ---------- SQL handlers: (pattern, handler(world, sql, params, match)) ----------
def _meter(w, s, p, m):
    f = w.meters.get(p[0])
    return [{"feeder_id": f}] if f else []


def _all_feeders(w, s, p, m):
    return [{"feeder_id": k, "areas": v["areas"]} for k, v in sorted(w.feeders.items())]


def _rated(w, s, p, m):
    f = w.feeders.get(p[0])
    return [{"rated_kw": float(f["rated_kw"])}] if f else []


def _feeder_zone(w, s, p, m):
    f = w.feeders.get(p[0])
    return [{"zone": f["zone"]}] if f else []


def _crew(w, s, p, m):
    c = w.crews.get(p[0])
    return [{k: c[k] for k in ("crew_id", "zone", "skill", "status")}] if c else []


def _feeder_info(w, s, p, m):
    f = w.feeders.get(p[0])
    if not f:
        return []
    return [{"zone": f["zone"], "areas": f["areas"], "customers": sum(1 for x in w.meters.values() if x == p[0])}]


def _outage(w, s, p, m):
    rows = [o for o in w.outages if o["feeder_id"] == p[0] and o["end_ts"] is None]
    return [{k: o[k] for k in ("event_id", "start_ts", "end_ts", "cause", "planned")} for o in rows[:1]]


def _recent(w, s, p, m):
    minutes = int(re.search(r"interval '(\d+) minutes'", s).group(1))
    cut = now() - timedelta(minutes=minutes)
    n = sum(1 for r in w.tables["agent_runs"].values()
            if (r.get("plan") or {}).get("feeder_id") == p[0] and r["created_at"] > cut)
    return [{"n": n}]


def _crews(w, s, p, m):
    return [{"crew_id": c["crew_id"], "skill": c["skill"]} for c in sorted(w.crews.values(), key=lambda c: c["crew_id"])
            if c["zone"] == p[0] and c["status"] == "available"]


def _insert(w, s, p, m):
    table, cols = m.group(1), [c.strip() for c in m.group(2).split(",")]
    row = {c: (json.loads(v) if c in JSON_COLUMNS and isinstance(v, str) else v) for c, v in zip(cols, p)}
    if table in w.rows:
        w.rows[table].append({**row, "ts": now()})
        return [row]
    key = {"agent_runs": "run_id", "tickets": "ticket_id", "dispatches": "idempotency_key"}[table]
    store = w.tables[table]
    taken = row[key] in store or (table == "dispatches" and any(d["run_id"] == row["run_id"] for d in store.values()))
    if taken:
        if "do nothing" in s:
            return []
        if "on conflict" not in s:
            raise psycopg.errors.UniqueViolation(f"duplicate key {row[key]} in {table} (fake)")
        if "do update" in s:             # the agent's upserts only set columns from the new row
            sets = re.search(r"do update set (.+?)(?: where .+?)?(?: returning .+)?$", s).group(1)
            for col in re.findall(r"(\w+) = excluded\.\w+", sets):
                store[row[key]][col] = row[col]
            for col, lit in re.findall(r"(\w+) = '([^']*)'", sets):
                store[row[key]][col] = lit
            _ticket_effect(w, store[row[key]])
            return [store[row[key]]]
    store[row[key]] = {**row, "created_at": now()}
    if table == "tickets":
        _ticket_effect(w, store[row[key]])
    if table == "dispatches":
        w.effect("dispatch", run_id=row.get("run_id"), crew=row.get("crew_id"))
    return [store[row[key]]]


def _ticket_effect(w, t):
    w.effect("ticket_draft" if t.get("status") == "draft" else f"ticket_{t.get('status')}", run_id=t.get("run_id"))


def _update(w, s, p, m):
    """UPDATE <table> SET a = %s, b = 'x' WHERE c = %s [AND d = 'y']: the forms the agent uses."""
    table, sets, where = m.group(1), m.group(2), m.group(3)
    where = re.sub(r" returning .+$", "", where)
    vals = iter(p)
    assign = []
    for part in sets.split(", "):
        col, val = [x.strip() for x in part.split("=", 1)]
        assign.append((col, next(vals) if val == "%s" else val.strip("'")))
    conds = []
    for part in where.split(" and "):
        col, val = [x.strip() for x in part.split("=", 1)]
        conds.append((col, next(vals) if val == "%s" else val.strip("'")))
    store = w.crews if table == "crews" else w.tables[table]
    hit = [r for r in store.values() if all(str(r.get(c)) == str(v) for c, v in conds)]
    for r in hit:
        for c, v in assign:
            before = r.get(c)
            r[c] = json.loads(v) if c in JSON_COLUMNS and isinstance(v, str) else v
            if table == "crews":
                w.effect("crew_status", crew=r["crew_id"], before=before, after=r[c])
            if table == "tickets" and c == "status":
                _ticket_effect(w, r)
    return [dict(r) for r in hit] if " returning " in s else len(hit)


def _select_by(table, key):
    def handler(w, s, p, m):
        cols = [c.strip() for c in m.group(1).split(",")]
        if table == "agent_steps":
            rows = sorted((r for r in w.rows[table] if r[key] == p[0]), key=lambda r: r["step_no"])
        else:
            rows = [r for r in w.tables[table].values() if r.get(key) == p[0]]
        return [{c: r.get(c) for c in cols} for r in rows]
    return handler


def _runs_list(w, s, p, m):
    rows = sorted(w.tables["agent_runs"].values(), key=lambda r: r["created_at"], reverse=True)
    return [{k: r.get(k) for k in ("run_id", "status", "priority_score")} for r in rows
            if p[0] is None or r["status"] == p[0]][:200]


def _audit_since(w, s, p, m):
    return [r for r in w.rows["audit_log"] if r.get("object") == p[0]]


HANDLERS = [
    (r"select feeder_id from meters where meter_id = %s", _meter),
    (r"select feeder_id, areas from feeders$", _all_feeders),
    (r"from feeders f where f.feeder_id = %s", _feeder_info),
    (r"^select rated_kw from feeders where feeder_id = %s", _rated),
    (r"^select zone from feeders where feeder_id = %s", _feeder_zone),
    (r"^select crew_id, zone, skill, status from crews where crew_id = %s", _crew),
    (r"from outage_events where feeder_id = %s", _outage),
    (r"select count\(\*\) as n from agent_runs where plan->>'feeder_id' = %s", _recent),
    (r"select crew_id, skill from crews where zone = %s and status = 'available'", _crews),
    (r"^insert into (\w+) \(([^)]*)\) values", _insert),
    (r"^update (\w+) set (.+?) where (.+)$", _update),
    (r"^select (.+?) from agent_runs where run_id = %s", _select_by("agent_runs", "run_id")),
    (r"^select run_id, status, priority_score from agent_runs where \(%s::text is null or status = %s\)", _runs_list),
    (r"^select (.+?) from agent_steps where run_id = %s", _select_by("agent_steps", "run_id")),
    (r"^select (.+?) from tickets where run_id = %s", _select_by("tickets", "run_id")),
    (r"^select (.+?) from dispatches where run_id = %s", _select_by("dispatches", "run_id")),
    (r"^select (.+?) from audit_log where object = %s", _audit_since),
]
