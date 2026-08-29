"""20-line ADK spike: one tool-using agent, one schema-returning agent, usage.

Run with real Vertex AI credentials: python scripts/adk_spike.py
"""
import asyncio, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pydantic import BaseModel
from agents.run import run_structured


class _Echo(BaseModel):
    answer: str


async def main():
    plan, calls, usage = await run_structured(
        "planner_incident",
        "Incident: luer disconnections on product P-2201. "
        "Org policy: baseline_days=90, windows=[30,60,90].",
        __import__("agents.schemas", fromlist=["IncidentPlan"]).IncidentPlan,
    )
    print("schema agent ->", plan.effectiveness.metric, "| usage:", usage)
    from agents.schemas import InvestigatorReport
    report, calls, usage = await run_structured(
        "investigator_training",
        "Requirement REQ-1: everyone on line L3 shift night trained on SOP-117 "
        "at revision >= C, completed after its effective date.",
        InvestigatorReport,
    )
    print("tool agent ->", report.status, "| tools:", [c.tool for c in calls], "| usage:", usage)


if __name__ == "__main__":
    asyncio.run(main())
