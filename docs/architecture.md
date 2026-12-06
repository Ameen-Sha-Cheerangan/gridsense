# Architecture note

GridSense is one Docker Compose stack (`infra/docker-compose.yml`): a gateway with the React console, five FastAPI
services, Postgres as the shared store, MLflow as the model registry, Azurite for raw files, and Prometheus with
Grafana for monitoring. The data is synthetic (`data/DATA_CARD.md`).

```mermaid
flowchart LR
    user([Operator's browser]) --> gw["gateway<br/>nginx + console, :8080"]

    gw -->|"/auth, /platform"| plat[platform-api]
    gw -->|/anomalies| anom[anomaly-api]
    gw -->|/forecast| fc[forecast-api]
    gw -->|"/ask, /documents"| kn[knowledge-api]
    gw -->|"/triage, /runs, /briefing"| ag[agent-api]

    ag -->|"tool: forecast"| fc
    ag -->|"tool: anomalies"| anom
    ag -->|"tool: procedure"| kn
    ag -->|"tools: locate_feeder, feeder_status,<br/>nearby_complaints, context;<br/>draft ticket; dispatch after approval"| db[(Postgres)]
    ag -.->|"extract, plan<br/>(rules if down)"| llm{{Gemini API}}
    kn -.->|"grounded answer<br/>(quote if down)"| llm

    plat --> db
    anom --> db
    fc --> db
    kn --> db

    sched["scheduler<br/>nightly 02:00 IST"] -->|"pipeline: clean and load"| db
    sched -->|"score with champion"| anom
    sched -->|"score with champion"| fc
    sched -->|monitoring| plat

    colab["offline training<br/>(Colab)"] -.->|"import as challenger"| reg[("MLflow registry")]
    plat -->|"gate: challenger vs champion,<br/>promote or reject, rollback"| reg
    anom -->|load champion| reg
    fc -->|load champion| reg
```

## How a request flows
- **Every call goes through the gateway** (`infra/gateway/nginx.conf`), which routes by path. It does not check
  tokens: each service checks the login token itself (decision record 0002), returns errors as
  `{code, message, request_id}`, and serves `/health`, `/ready`, `/model-info` and `/metrics`.
- **Services never import each other's code.** They talk over HTTP and through the shared tables
  (`contracts/tables.sql`); API shapes are in `contracts/api/`.

## The agent's tool calls
A complaint posted to `/triage` is extracted (Gemini, or the rules when it is down or there is no key), then a
planner proposes one read-only tool at a time and code checks and runs it (decision records 0006, 0013). Four tools
read Postgres; three call other services over HTTP with the caller's token: `forecast` (forecast-api),
`anomalies` (anomaly-api) and `procedure` (knowledge-api). The run is bounded by 8 proposals and 20 s (0007).
Priority is computed in code (0016). The plan waits for a named approver; only `approve` writes the ticket and
changes the crew, once per run (0008), with per-user rate limits (0015).

## The model gate
Models are trained offline, never in the stack, CI or a request (0005). An imported model is registered in MLflow as
**challenger**. `POST /api/v1/platform/models/{name}/gate` compares it with the **champion** on the model's gate
metric and fixed holdout, and promotes or rejects it. Rollback moves the champion alias back (0003). The anomaly and
forecast services load only the champion. A model with no champion gets a stand-in that needs no training.

## Data and monitoring
The scheduler (`services/platform/pipeline/scheduler.py`, decision record 0018) loads the data on first start and
every night: pipeline (validate, quarantine, load; retried), forecast errors, monitoring (drift and staleness,
0004), then scoring with each champion. It never trains: a trigger is reported as "retrain needed". Prometheus
scrapes every service's `/metrics`; alert rules are in `infra/monitoring/alerts.yml`.

## Where the choices are explained
Gateway and auth 0002; model gate 0003; drift 0004; offline training 0005; agent 0006–0008, 0013, 0015, 0016;
language model 0009; knowledge 0010–0012, 0017; scheduler 0018; vector store 0019; embedding model 0020; no agent
framework 0021. All in `docs/decisions/`.
