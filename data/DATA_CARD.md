# Data card

| Item | Statement |
|---|---|
| Origin | Synthetic data produced by the programme for training. Not real customers, not a real utility. |
| Period | Feeder load and weather: 2023-01-01 to 2024-09-30. Meter readings: 2024-01-01 to 2024-09-30. |
| Resolution | Hourly. Meter values are energy in the hour (kWh). Feeder values are average power in the hour (kW). |
| Time | Source systems use different time formats and zones. The contract (`contracts/conventions.md`) says UTC storage. |
| Quality | Raw and imperfect, as in production. Cleaning rules are decided and documented by the Platform squad. |
| Labels | `inspections.csv` holds partial, non-random inspection outcomes. There is no complete ground truth available to trainees. |
| Held back | October to December 2024 for review. |

## Known limits (state these in your own reports)
- Relationships between weather, calendar and demand are simplified compared with the real world.
- Complaint texts are written in a limited number of styles; real text is messier. Mixed-language phrases are illustrative.
- Documents are fictional. Numbers in them are not real standards.
- The holiday list is illustrative.
- Results measured on this data show how well a method works on this data. They do not prove it will work on a real network.

## Platform squad
Extend this card with what your pipeline found: row counts, quarantined rows and reasons, repairs applied, and anything a downstream squad must know. Use `docs/templates/data_quality_report.md`.
