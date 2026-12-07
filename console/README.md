# console: the React application

**Brief section:** 7 (criteria in 11.7). One application with one panel per area, so the operator sees a single
product. React 19 with TypeScript (strict), built with Vite, TanStack Query for server data, React Router.
In the stack it is built into the `gateway` image and served at http://localhost:8080.

## How it is built
| Path | What it does |
|---|---|
| `src/api/client.ts` | The one way to call an API: adds the token and `X-Request-ID`, turns every error into `{code, message, request_id}`, sends you to login on 401 |
| `src/api/types.ts` | Request and response types, matching `contracts/api/*.yaml` |
| `src/app/App.tsx`, `src/app/auth.tsx` | Routes, login, auth guard, role-aware navigation, layout |
| `src/shared/states.tsx`, `src/shared/LineChart.tsx` | Loading, error (with request ID), empty and degraded views; the chart |
| `src/features/<area>/` | One folder per panel |

The token is kept in `sessionStorage`: it survives a page reload but not a closed tab, and it is never put in a
URL or logged. The trade-off: any script running on the page could read it, so the page loads no third-party scripts.

## Panels
| Panel | Route | Roles | What it shows |
|---|---|---|---|
| Operator Home | `/` | all | tomorrow's peak per feeder, high-priority anomalies, runs awaiting approval, system health |
| Anomaly Inbox | `/anomalies` | operator | ranked meters, filters, meter detail against peers, reason chips, confirm / false-positive (asks before saving) |
| Forecast Explorer | `/forecast` | operator, planner | feeder selector, actual against forecast, peak marker, accuracy against baselines, model version |
| Knowledge Assistant | `/knowledge` | operator, engineer | the answer from `POST /ask` (one response, not streamed), its sources as quoted passages with document, section and page, clear refusal, how the answer was made (model and prompt, or the quoted passage and why), the caveat, thumbs up or down with an optional note under each answer (`POST /ask/feedback`, sent once) |
| Operations Console | `/operations` | operator | complaint inbox, step-by-step trace streamed from `GET /runs/{id}/stream` with a cancel, priority terms, the plan's versions and hand-overs to the rules, the draft ticket and the dispatch, approve / reject after a confirmation, with an `Idempotency-Key` |
| Platform Health | `/platform` | admin | services, pipeline runs, quarantine, drift, models, releases, gate and rollback, raw file upload |

`admin` sees every panel.

## Check it by hand
```bash
npm ci && npm run dev            # Vite on :5173, proxies /api to the gateway on :8080 (start the stack first)
npx tsc -b && npm run build      # type check and build: run before every pull request
```
- Log in as each demo user: each sees only its panels; an unknown route goes back to Home.
- `docker compose stop forecast-api`, reload Forecast Explorer and Operator Home: a degraded card names the service, the rest still works. Start it again afterwards.
- Approve a run in the Operations Console: a confirmation says what will happen (ticket, crew) before anything is sent; Confirm is disabled while it runs. Each decision carries an `Idempotency-Key`: pressing Confirm again after an error gets the first answer back; deciding the run again from another tab shows the 409 message with its request ID.
- Record an inspection in the Anomaly Inbox: a confirmation names the outcome and the meter before it is saved.
- Every forecast shows its model version.
- Rate an answer in the Knowledge Assistant: pick thumbs up or down, add a note if you like, send. It shows "Feedback recorded" and cannot be sent again for that answer; with knowledge-api stopped, the error shows with its request ID and a retry. Asking again gives a fresh control.
- Open a run: its steps arrive from the stream one by one (triage stores them when the run ends, so today they come together); Cancel stops reading and marks the trace as partial.

## What is left (against brief 7.2)
- Show times in Asia/Kolkata explicitly: `src/shared/states.tsx` formats with the browser's own time zone today.
- Component tests for the non-trivial logic (none yet).
