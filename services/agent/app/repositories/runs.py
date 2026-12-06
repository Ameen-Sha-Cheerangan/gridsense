"""All SQL the agent's routes run (runs, steps, tickets, crews, audit). The routes in app/api/v1/routes.py decide; these
functions only read and write. Each takes the request's connection; the route commits (or the connection does)."""
import json


def store_run(conn, item: dict) -> None:
    """Write one triage run, its steps and its audit entry (also used for runs kept while the database was down)."""
    r = item["run"]
    conn.execute("""INSERT INTO agent_runs (run_id, complaint_id, status, priority_score, priority_breakdown, plan, model_version)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                 (r["run_id"], r["complaint_id"], r["status"], r["priority_score"],
                  json.dumps(r["priority_breakdown"]), json.dumps(r["plan"], default=str), r["model_version"]))
    for s in item["steps"]:
        conn.execute("INSERT INTO agent_steps (run_id, step_no, tool, args, result) VALUES (%s, %s, %s, %s, %s)",
                     (r["run_id"], s["step_no"], s["tool"], json.dumps(s["args"]), json.dumps(s["result"], default=str)))
    a = item["audit"]
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, 'triage', %s, %s, %s)",
                 (a["actor"], r["run_id"], a["request_id"], json.dumps(a["detail"])))


def list_runs(conn, status: str | None) -> list[dict]:
    return conn.execute("""SELECT run_id, status, priority_score FROM agent_runs
                           WHERE (%s::text IS NULL OR status = %s)
                           ORDER BY created_at DESC LIMIT 200""", (status, status)).fetchall()


def get_run(conn, run_id: str) -> dict | None:
    return conn.execute("SELECT run_id, status, plan, priority_breakdown FROM agent_runs WHERE run_id = %s",
                        (run_id,)).fetchone()


def get_steps(conn, run_id: str) -> list[dict]:
    """The run's steps in the order they were taken."""
    return conn.execute("SELECT step_no, tool, args, result, ts FROM agent_steps WHERE run_id = %s ORDER BY step_no",
                        (run_id,)).fetchall()


def lock_run(conn, run_id: str) -> dict | None:
    """The run, locked until the transaction ends, so two decisions on it cannot interleave."""
    return conn.execute("SELECT run_id, status, priority_score, plan FROM agent_runs WHERE run_id = %s FOR UPDATE",
                        (run_id,)).fetchone()


def get_crew(conn, crew_id: str) -> dict | None:
    return conn.execute("SELECT crew_id, zone, skill, status FROM crews WHERE crew_id = %s", (crew_id,)).fetchone()


def feeder_zone(conn, feeder_id: str) -> dict | None:
    return conn.execute("SELECT zone FROM feeders WHERE feeder_id = %s", (feeder_id,)).fetchone()


def open_ticket(conn, ticket_id: str, run_id: str, priority, approved_by: str, feeder_id, crew_id, action) -> None:
    """Open the ticket drafted at triage (or create it, if the draft is missing)."""
    conn.execute("""INSERT INTO tickets (ticket_id, run_id, priority, status, approved_by, feeder_id, crew_id, action)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (ticket_id) DO UPDATE SET status = excluded.status,
                      approved_by = excluded.approved_by, crew_id = excluded.crew_id, action = excluded.action,
                      decided_at = now()""",
                 (ticket_id, run_id, priority, "open", approved_by, feeder_id, crew_id, action))


def cancel_draft_ticket(conn, ticket_id: str) -> None:
    conn.execute("UPDATE tickets SET status = 'cancelled' WHERE ticket_id = %s AND status = 'draft'", (ticket_id,))


def save_decision(conn, run_id: str, status: str, plan: dict) -> None:
    conn.execute("UPDATE agent_runs SET status = %s, plan = %s WHERE run_id = %s",
                 (status, json.dumps(plan, default=str), run_id))


def audit(conn, actor: str, action: str, run_id: str, request_id: str, detail: dict) -> None:
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, %s, %s, %s, %s)",
                 (actor, action, run_id, request_id, json.dumps(detail)))


def briefing_counts(conn) -> dict:
    return conn.execute("""SELECT
          (SELECT count(*) FROM agent_runs WHERE status = 'pending_approval') AS pending,
          (SELECT count(*) FROM agent_runs WHERE status = 'escalated')        AS escalated,
          (SELECT count(*) FROM tickets WHERE status = 'open')                AS open_tickets""").fetchone()
