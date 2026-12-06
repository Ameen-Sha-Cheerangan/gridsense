# Contracts

The agreement that lets each area build independently (brief 5 and 9.1).

| File | Purpose |
|---|---|
| `tables.sql` | The shared tables (the database is created from `infra/db/init/` and `infra/db/migrations/`, which follow it) |
| `conventions.md` | Time (store UTC, show Asia/Kolkata), units, identifiers, errors, versioning, secrets, health endpoints |
| `api/<service>.yaml` | OpenAPI file for platform, anomaly, forecast, knowledge and agent |

## Rules
- Additive changes (a new field, a new endpoint) are fine. Renaming or removing breaks the console, the agent and
  the contract tests; a breaking change needs `/api/v2`.
- A change is proposed by pull request and agreed with every area that consumes it.
- Every operation has at least one example. A field the service can send as `null` is marked `nullable: true`.

## How it is checked
Each service's `tests/test_contract.py` (the same file in every service) reads its file here and checks that:
- every path, method and query parameter is served;
- every operation has an example, and every JSON example matches its schema;
- the body of each main success response matches its schema: every property listed here must be present with the
  stated type (extra properties are fine), so renaming or dropping a field fails the test;
- error bodies (401, 403, 404, 422) are the envelope `{code, message, request_id}`, with the request's id.

The calls that produce each response, through the fake database, are in the service's `tests/contract_calls.py`.
A new operation with a JSON body needs a call there, or the test fails.
`cd services/<service> && python -m pytest tests/test_contract.py -q`

By hand, with the stack running: compare `http://localhost:8080/docs` (platform) with `api/platform.yaml`.
