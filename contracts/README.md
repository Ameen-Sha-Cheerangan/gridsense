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

## Check it by hand
- Each service's `tests/test_contract.py` checks that every path, method and query parameter in its file here exists in the running app:
  `cd services/<service> && python -m pytest tests/test_contract.py -q`.
- With the stack running, compare `http://localhost:8080/docs` (platform) with `api/platform.yaml`.

## What is left
- The contract tests do not compare response bodies with the schemas yet. Adding that check would catch a renamed
  or removed field before the console or the agent breaks (brief 9.1, pass gate 5).
