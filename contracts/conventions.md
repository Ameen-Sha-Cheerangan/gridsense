# Conventions every service follows

| Topic | Rule |
|---|---|
| Time | Store UTC (ISO 8601). Display in Asia/Kolkata. `ts_start` is the instant an hour **begins**. |
| Units | Power in kW, energy in kWh, temperature in degrees C. Units appear in field names. |
| Identifiers | Strings with a stable prefix: feeders `F01`, meters `M000123`, crews `C01`. Never reused. |
| Versioning | API paths start with `/api/v1`. A breaking change creates `/api/v2`. |
| Errors | One JSON envelope for every error: `{"code": "...", "message": "...", "request_id": "..."}` with the right HTTP status. |
| Provenance | Every prediction, score and generated answer stores the model, index or prompt version that produced it. |
| Idempotency | Jobs and write endpoints are safe to retry. The same request twice never creates two tickets or two forecast rows. |
| Secrets | Never in the repository. `.env` is git-ignored. `.env.example` lists variable names only. |
| Health | Every service exposes `/health` (alive), `/ready` (dependencies usable) and `/model-info` (or `/index-info`). |
| Request IDs | Accept `X-Request-ID`, generate one if absent, return it, and log it. |

The raw files in `data/raw` do NOT follow these conventions. Bringing them into line is part of the Platform squad's work.
