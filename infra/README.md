# infra: the stack, gateway, database and monitoring

**Brief sections:** 8.1, 9.2, 9.3, Appendix A. `compose.yaml` in the repository root includes
`infra/docker-compose.yml`, so `docker compose ...` works from the root. Secrets come from `.env` (copy
`.env.example`); images are tagged with the commit (`GIT_SHA`), never `latest`.

## What is here
| Path | What it does |
|---|---|
| `docker-compose.yml` | The whole stack, started in order by health checks (below) |
| `gateway/nginx.conf` | One front door on :8080: serves the console, routes each `/api/v1/...` path to its service, adds `X-Request-ID`, answers a 503 envelope when a service is down |
| `db/init/` | First start only: contract tables (`01_tables.sql`), platform tables (`02_platform_additions.sql`), least-privilege roles (`03_roles.sh`: `app_rw` for services, the pipeline user for loading) |
| `db/migrations/` | Numbered schema changes (`0001_baseline.sql`, `0002_model_releases.sql`), applied once each by the `migrate` container |
| `monitoring/prometheus.yml`, `monitoring/alerts.yml` | Scrapes every service's `/metrics`; 9 alert rules: ServiceDown, PipelineStale, PipelineFailed, QuarantineHigh, DriftMajor, FeederDataStale, ForecastErrorDrift, RetrainNeeded, LabelDrift |
| `monitoring/grafana/` | Provisioned data source and the "GridSense platform health" dashboard |

## Containers and start order
| Container | Host port | Starts after |
|---|---|---|
| `db` (Postgres 16) | 5432 | – |
| `migrate` (one-off) | – | db healthy |
| `azurite` (blob storage) | 127.0.0.1:10010 | – |
| `raw-seed` (one-off upload of `data/raw`) | – | azurite healthy |
| `mlflow` | 5000 | – |
| `platform-api` | (gateway only) | db healthy, migrate done, azurite healthy |
| `anomaly-api`, `forecast-api` | (gateway only) | db healthy, migrate done, MLflow healthy |
| `knowledge-api`, `agent-api` | (gateway only) | db healthy, migrate done |
| `pipeline` (one-off, `docker compose run --rm pipeline`; not needed on first start) | – | db healthy, raw-seed done |
| `scheduler` (first start: loads the data if no load has succeeded, registers stand-in champions; nightly 02:00 IST; never trains, `RETRAIN_POLICY=off`) | – | raw-seed done; platform, anomaly and forecast APIs healthy |
| `gateway` (nginx + console) | 8080 | platform-api healthy |
| `prometheus`, `grafana` | 9093, 3001 | – |

`MODEL_VERSION` per service is set here: bump it when that service's model, index or prompt changes.

## Check it by hand
```bash
docker compose down -v && docker compose up -d --build              # fresh stack: nobody runs the pipeline by hand
docker compose logs -f scheduler | grep -m1 "first start: done"     # about 5 minutes; expect ok=True
docker compose restart gateway                                      # nginx re-resolves the rebuilt services
docker compose config --quiet && echo valid      # the file parses with your .env
docker compose ps                                # every long-running container "healthy"
scripts/smoke.sh                                 # gateway, then /health and /ready of every API
curl -s localhost:8080/health                    # the gateway itself
docker compose stop knowledge-api && curl -s -X POST localhost:8080/api/v1/ask   # 503 envelope, not a crash
docker compose start knowledge-api
```
Simulate CI locally: `COMPOSE_PROJECT_NAME=gridsense-ci docker compose up -d --build`, run the checks, then
`docker compose -p gridsense-ci down -v`.

## Delivery (`.github/workflows/ci.yml`, `scripts/`)
On every pull request and push to `main`: lint (ruff), the tests of each changed service (path filter), a
Compose build with commit-tagged images, then the full stack: CI waits for the scheduler's "first start: done
ok=True" (data loaded, stand-in champions registered, nothing trained) and runs the smoke test and
`tests/integration` with `INTEGRATION_FRESH_STACK=1`, which checks that both champions are the stand-ins. On
`main` only: the six `gridsense-*` images are pushed to ghcr.io. `scripts/deploy.sh` builds and starts the
current commit, runs the smoke test, and starts the previous tag again if it fails.

## What is left
- Alert delivery (Alertmanager to email or chat).
- `.github/CODEOWNERS`, once all collaborators have joined.
