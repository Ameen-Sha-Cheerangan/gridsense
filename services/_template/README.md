# Service template

Copy this folder to start a new GridSense service. The four squad services were made from it.

What it gives you, matching `contracts/conventions.md`:
- token checking with the platform's JWT secret: `Depends(require_role("operator"))` (admin passes everywhere)
- the error envelope `{code, message, request_id}` for every error, and `X-Request-ID` on every response
- JSON logs, `/health`, `/ready` (checks the database), `/model-info`, `/metrics`
- a database pool opened once; `Depends(get_conn)` gives a connection that commits when the request succeeds
- tests that run without Docker: `tests/conftest.py` has a fake database and an `auth(role)` helper,
  and `tests/test_basics.py` checks that every `/api/v1` route refuses requests without a token

To add a service called `foo`:
1. `cp -r services/_template services/foo`, then write `app/api/v1/routes.py`.
2. Add a `foo-api` block to `infra/docker-compose.yml` (copy `anomaly-api`) and a route in `infra/gateway/nginx.conf`.
3. Add `foo` to the path filters in `.github/workflows/ci.yml`.
