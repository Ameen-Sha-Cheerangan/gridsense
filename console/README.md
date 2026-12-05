# console: the React application

One application, one panel per squad. React with TypeScript (strict), built with Vite.

| Panel | Owner | Folder |
|---|---|---|
| Shell, Operator Home, Platform Health | Platform | `src/app/`, `src/features/platform/` |
| Anomaly Inbox | Anomaly | `src/features/anomalies/` |
| Forecast Explorer | Forecast | `src/features/forecast/` |
| Knowledge Assistant | Knowledge | `src/features/knowledge/` |
| Operations Console | Agent | `src/features/operations/` |

Request and response shapes come from `contracts/api/*.yaml` and are typed in `src/api/types.ts`; agree a
change with the service before using it. Shared pieces (`src/api/` client, `src/shared/` components) change by
pull request.

Run it: `npm ci && npm run dev` (Vite on :5173, proxies `/api` to the gateway on :8080, so start the stack first).
Check before a pull request: `npx tsc -b && npm run build`.
Read Section 7 of the brief. Every view must handle loading, error, empty and degraded states.
