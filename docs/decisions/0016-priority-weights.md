# Decision record 0016: priority weights

**Squad / author:** Operations Agent  
**Status:** accepted

## Context
Every triage run gets a priority score, computed in code and never in a prompt (`priority()`,
`services/agent/app/services/triage.py`):

`score = w1·ln(1 + customers) + w2·critical + w3·hazard + w4·hours`, with **w1 = 1.0, w2 = 3.0, w3 = 5.0, w4 = 0.5**.

Each term and weight is stored with the run (`priority_breakdown`) and shown in the console, which lists complaints
highest score first. The score orders that list only. It does not decide the action: a hazard escalates at once
whatever its score, and nothing is dispatched without a named approver (decision record 0008).

The order the score must follow is written in the control room's procedure, SOP-01 §5.1: *"safety hazard first, then
critical facilities (hospitals, water pumping stations, emergency services), then the number of customers affected,
then the age of the outage."* The weights turn that order into a sum that stays readable term by term.

What the inputs can be, in this data:
- **customers**: 1 for a `no_power_single` or `meter` complaint (unless five complaints on the feeder within 20 minutes
  make it a cluster, SOP-01 §4.1), otherwise the feeder's meter count (`tool_context()`). Every one of the 12 feeders has 50 meters
  (`data/raw/feeders.csv`, `n_meters`), so the term is ln 2 = 0.693 or ln 51 = 3.932.
- **critical**: 1 when the feeder's areas name a hospital, water works or pumping station (`CRITICAL_WORDS`):
  F03 (Hospital Road) and F07 (Water Works Road).
- **hazard**: the extraction's hazard flag, which code can raise but never lower (`safety_floor()`, decision record
  0013).
- **hours**: the duration written in the complaint (`minutes_without_supply` / 60), 0 when none is stated. In
  `data/raw/complaints.csv`, 209 of 1,602 complaints state one: median 0.38 h, longest 1.87 h (the rules'
  duration pattern from `extract_rules()` run over the file). The 59 outages in `data/raw/outage_events.csv` lasted
  median 2.77 h, longest 8.77 h.

## Options considered
1. **A strict order (sort by hazard, then critical, then customers, then hours).** Follows SOP-01 exactly, but one
   extra customer could never outweigh any amount of waiting, and a list sorted on four keys has no single number
   to show or explain.
2. **A trained ranking.** There are no labelled priorities to learn from, and the brief asks for a function with
   a reason per weight.
3. **A weighted sum with weights spaced so the SOP order holds for the inputs this data can produce. Chosen.**

## Decision
The reason for each weight:
- **Customers, 1.0 on ln(1 + customers).** The base unit. The logarithm gives a whole feeder (50 customers, 3.93)
  a clear lead over one premise (0.69), while ten times more customers does not count ten times more, so the size of
  an outage cannot drown the safety and critical-site terms. With 50 meters on every feeder, the term only
  separates "one premise" from "a feeder" in this data.
- **Critical site, 3.0.** SOP-01 puts critical facilities before customer count. 3.0 is close to the whole
  customers term of a feeder (3.93), so a feeder with a hospital or water works scores 6.93 against 3.93 for any
  other feeder. A single premise on a critical feeder (3.69) still ranks below a whole feeder out (3.93): the flag
  comes from the feeder's areas, so that house is not the hospital.
- **Hazard, 5.0.** SOP-01 puts safety first, and SOP-03 §1.2 says safety takes priority over restoring supply. A
  hazard run counts its whole feeder, so it scores at least 5.0 + 3.93 = 8.93, above a critical feeder's outage
  even with the longest stated duration (3.0 + 3.93 + 0.5 × 1.87 = 7.87).
- **Hours, 0.5 per hour.** SOP-01 puts the outage's age last, so it is a tie-breaker. At 0.5 an hour, the longest
  stated duration (1.87 h) adds 0.93: it reorders complaints of the same kind but cannot lift one premise over a
  feeder (that needs 6.5 h) or over a hazard (10 h, longer than any outage in the record, 8.77 h).

**The one case where the sum breaks SOP-01.** A model extractor may return `no_power_single` (or `meter`) with
`hazard: true`; code keeps the raised flag and the category, so the run counts 1 customer and scores
5.0 + 0.69 = 5.69, below a critical feeder's outage (6.93). The run is still escalated at once with
`escalate_immediately` and shown as escalated; only its place in the list is lower. The rules extractor cannot
produce this case (it sets the hazard flag only with the category `hazard`). It is kept, not fixed, because the
action does not depend on the score.

**Checked by** `services/agent/tests/test_agent.py`: `test_priority_terms_add_up` (the terms add up to the score,
the hazard term is 5.0) and `test_priority_order_of_decision_record_0016` (every order above, the 6.5 h and 10 h
crossings, and the 5.69 < 6.93 case).

## Consequences
- The score is explainable term by term in the console, and changing a weight is one line (`WEIGHTS`).
- The weights were set from the procedure's order and this data's ranges, not tuned on outcomes: there are no
  labelled priorities to tune on.
- **Age is the complainant's stated duration, not SOP-01 §5.2's** "first complaint or first telemetry alarm". A
  complaint that states no duration gets 0 hours. Counting from the first complaint on the feeder would follow the
  SOP more closely.
- Revisit if feeders with different meter counts are loaded (the customers term then varies more), if longer
  stated durations appear, or if the hazard-on-one-premise case shows up in live runs: then raise w3 above 6.24
  (3.0 + 3.93 − 0.69), or count the feeder for any hazard run.
