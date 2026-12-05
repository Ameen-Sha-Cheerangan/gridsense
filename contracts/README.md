# Contracts

The agreement that lets five squads work independently.

| File | Purpose |
|---|---|
| `tables.sql` | Starter definition of the shared tables |
| `conventions.md` | Time, units, identifiers, errors, versioning, secrets, health endpoints |
| `api/*.yaml` | Starter OpenAPI specification for each service |

## Rules
- The Platform squad owns this folder. Anyone may propose a change by pull request.
- A change needs approval from every squad that consumes the thing being changed.
- Additive changes (a new field, a new endpoint) are fine. Breaking changes need a new API version.
- The specifications are a **starting point**. The owning squad completes them with examples, constraints and any extra endpoints.
- Contract tests (see `tests/integration/README.md`) check that real services match these files.
