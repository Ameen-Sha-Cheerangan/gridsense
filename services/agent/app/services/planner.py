"""Who chooses the next tool. The planner proposes, code disposes (brief 8.5).

A planner sees a PlannerView (validated extraction fields, what the tools have observed so far, which tools ran or
failed, which tools are allowed, steps left) and proposes one step: a tool with arguments, or "finish". It never
sees the complaint text, so text written by a stranger cannot steer the choice of tools. Its output is a plain dict,
validated by code against PlanStep (extra fields fail). Then code checks the tool is on the allow-list for the
category, has no side effect, has not run yet, and gets arguments that match what was observed (the located
feeder, the run's category). Anything else is refused and recorded, and counts against the step budget.

RulesPlanner is the deterministic planner used today. An LLM planner implements the same next_step() and returns
the same dict; the rules stay as its fallback.
"""
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class PlanStep(BaseModel):
    """One proposal from a planner. tool=None means "enough evidence, finish"."""
    model_config = ConfigDict(extra="forbid")

    tool: str | None = Field(default=None, max_length=40)
    args: dict = Field(default_factory=dict)
    reason: str = Field(default="", max_length=300)


@dataclass
class PlannerView:
    """Everything a planner may know. Built by code from validated fields and tool results only."""
    category: str
    hazard: bool
    meter_known: bool
    observed: dict                  # feeder_id, known_outage, cluster, forecast_peak_kw, ... (no complaint text)
    called: list[str]
    failed: list[str]
    allowed: list[str]
    tool_purposes: dict[str, str] = field(default_factory=dict)
    steps_left: int = 0


class Planner(Protocol):
    name: str
    version: str

    def next_step(self, view: PlannerView) -> dict: ...


def step(tool: str | None, reason: str, **args) -> dict:
    return {"tool": tool, "args": args, "reason": reason}


class RulesPlanner:
    """Chooses the next tool from what has been observed. Each branch states why, and the reason is stored in the
    trace. The paths differ by observation: a known outage skips the neighbour count and the forecast; a cluster
    found for a "single premise" complaint brings in the forecast; a transformer that the forecast already shows
    near its rating skips the anomaly list; a failed tool is never called again."""
    name = "rules"
    version = "rules-planner-1"

    def next_step(self, v: PlannerView) -> dict:
        o, done = v.observed, set(v.called) | set(v.failed)
        f = o.get("feeder_id")

        def todo(tool: str) -> bool:
            return tool in v.allowed and tool not in done

        if todo("locate_feeder"):
            return step("locate_feeder", "place the complaint on a feeder before anything else")
        if f is None:
            return step(None, "no feeder found: nothing more can be checked")

        if v.category == "hazard":                   # escalate fast: safety procedure and who can go, nothing else
            if todo("procedure"):
                return step("procedure", "safety procedure for the hazard", category="hazard")
            if todo("context"):
                return step("context", "customers, critical sites and crews in the zone for the safety team",
                            feeder_id=f)
            return step(None, "hazard: enough to hand to a human now")

        if v.category in ("outage_feeder", "no_power_single"):
            if todo("feeder_status"):
                return step("feeder_status", "is the feeder already in a known outage or planned shutdown? "
                                             "(SOP-01 §4.2)", feeder_id=f)
            if o.get("known_outage"):
                pass                                  # the event explains the complaint: neighbours and forecast add nothing
            else:
                if todo("nearby_complaints"):
                    why = ("is it really one house? count complaints on the feeder (SOP-01 §4.1)"
                           if v.category == "no_power_single" else "how many complaints on this feeder in 20 minutes "
                                                                   "(SOP-01 §4.1)")
                    return step("nearby_complaints", why, feeder_id=f)
                if todo("forecast") and (v.category == "outage_feeder" or o.get("cluster")):
                    return step("forecast", "expected load when supply is restored on the feeder", feeder_id=f)

        if v.category == "voltage":
            if todo("forecast"):
                return step("forecast", "is the transformer close to its rating? (SOP-05)", feeder_id=f)
            near_rating = (o.get("forecast_peak_kw") is not None and o.get("rated_kw")
                           and o["forecast_peak_kw"] >= 0.9 * o["rated_kw"])
            if todo("anomalies") and not near_rating:
                return step("anomalies", "load does not explain it: look for flagged meters on the feeder",
                            feeder_id=f)

        if v.category == "meter" and todo("anomalies"):
            return step("anomalies", "is this feeder's meter flagged by the anomaly model?", feeder_id=f)

        if todo("procedure"):
            return step("procedure", "which procedure applies", category=v.category)
        if todo("context"):
            return step("context", "customers, critical sites and free crews in the zone", feeder_id=f)
        return step(None, "evidence complete")
