## What changed
<!-- One or two sentences. Which service or panel? -->

## How I checked it
- [ ] `python -m pytest -q` passes in my service folder (or `npx tsc -b && npm run build` for the console)
- [ ] Response shapes still match `contracts/api/` (the contract test passes)
- [ ] For a model change: trained through the batch job, gate evidence logged to MLflow, `MODEL_VERSION` bumped
- [ ] No `.env`, secrets, data files or model files committed

## Numbers (for a model)
<!-- Metric on the fixed holdout, against the current champion and the baseline. -->
