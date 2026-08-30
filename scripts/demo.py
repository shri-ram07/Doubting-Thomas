"""E2E demo rehearsal: the full §0 success path against real GCP.

Modes:
  in-process (default): drives the FastAPI app directly with SYNC_JOBS=true;
      needs GCP credentials (Firestore, BigQuery, Vertex AI).
  --base-url https://thomas-...run.app : drives the deployed service over HTTP
      (real Cloud Tasks); state assertions still read Firestore directly.

Steps: seed register -> contracts -> claim ACT-0417-1 (phase 1) -> REJECTED with
8 named gaps -> seed phase 2 -> reclaim -> VERIFIED -> ACT-0417-2 -> VERIFIED ->
WATCHING -> [optional --recurrence] -> simulate d30 PASS -> d60 FAIL -> REOPENED
+ approval -> approve -> HOLD_PLACED. Prints a checklist; exit code 0 iff all pass.

Usage: python scripts/demo.py [--base-url URL] [--reset] [--recurrence] [--ui-auth user:pw]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("SYNC_JOBS", "true")
os.environ.setdefault("DEMO_MODE", "true")

import httpx

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


class HttpDriver:
    """Drives mutations through the HTTP routes (in-process or deployed)."""

    def __init__(self, base_url: str | None, auth: tuple[str, str] | None):
        if base_url:
            headers = {}
            id_token = os.environ.get("ID_TOKEN")  # for Cloud Run services requiring run.invoker
            if id_token:
                headers["Authorization"] = f"Bearer {id_token}"
            self.client = httpx.Client(
                base_url=base_url, auth=auth, headers=headers, timeout=120, follow_redirects=False
            )
            self.remote = True
        else:
            from fastapi.testclient import TestClient
            from app.main import app

            self.client = TestClient(app, follow_redirects=False)
            self.remote = False

    def post(self, path: str, data: dict) -> httpx.Response:
        response = self.client.post(path, data=data)
        assert response.status_code in (200, 303), f"POST {path} -> {response.status_code}: {response.text[:300]}"
        return response


def wait_for(predicate, timeout_s: int = 180, interval_s: float = 3.0, name: str = "condition"):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval_s)
    raise TimeoutError(f"timed out waiting for {name}")


def reset(store) -> None:
    print("Resetting demo documents ...")
    client = store._client
    for incident_id in ("INC-0417", "INC-0442"):
        for collection in ("verification_runs", "effectiveness_checks", "approvals", "events", "actions"):
            for snap in client.collection(collection).where("incident_id", "==", incident_id).stream():
                snap.reference.delete()
        client.collection("incidents").document(incident_id).delete()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--recurrence", action="store_true")
    parser.add_argument("--ui-auth", default=None, help="user:password for basic auth")
    args = parser.parse_args()

    from domain.models import (
        ActionState, ApprovalState, CheckState, EventType, Incident, IncidentState,
    )
    from infra.clock import now
    from store import get_store
    from store.firestore_store import FirestoreStore
    import store as store_pkg

    store_pkg.use_store(FirestoreStore())
    store = get_store()
    if args.reset:
        reset(store)

    auth = tuple(args.ui_auth.split(":", 1)) if args.ui_auth else None
    driver = HttpDriver(args.base_url, auth)
    remote = driver.remote

    def action_state(action_id: str) -> ActionState:
        return store.get("actions", action_id).state

    def settled(action_id: str):
        def _done():
            state = action_state(action_id)
            return state if state not in (ActionState.CLAIMED, ActionState.VERIFYING, ActionState.PENDING_CONTRACT) else None
        return _done

    print("== 1. Seed register (INC-0417 + two actions) ==")
    if store.get("incidents", "INC-0417") is None:
        store.put("incidents", Incident(
            incident_id="INC-0417",
            title="Luer connector disconnections on Cardio-Set 12",
            description=(
                "14 customer complaints: luer connectors disconnecting from Cardio-Set 12 "
                "(P-2201) tubing during use. Root cause: worn torque driver on line L3 and "
                "night-shift operators skipping the torque verification step."
            ),
            product_id="P-2201", line_id="L3", sop_ids=["SOP-117"],
            opened_at=now() - timedelta(days=100),
        ))
    if remote:
        # jobs must reach this incident through the service; plan derivation via job route is
        # equivalent — the UI create form isn't used because opened_at must be 100 days ago.
        pass
    from workflows.plan import derive_incident_plan
    from workflows.recurrence import check_recurrence
    import asyncio

    asyncio.run(derive_incident_plan("INC-0417"))
    # POST /incidents enqueues the recurrence check too, and that job is what stores the
    # incident embedding. This incident was seeded straight into the store (opened_at must
    # be 100 days ago), so run it here as well or INC-0417 is invisible to --recurrence.
    asyncio.run(check_recurrence("INC-0417"))
    incident = store.get("incidents", "INC-0417")
    check("incident seeded with plan", incident is not None and incident.plan_status.value in ("READY", "FAILED"),
          f"plan_status={incident.plan_status}")

    for action_id, text in (
        ("ACT-0417-1", "Retrain all Line 3 night-shift operators on SOP-117 rev C (torque verification step)"),
        ("ACT-0417-2", "Revise SOP-117 to add the torque verification step (0.45 N-m check) and make it effective"),
    ):
        if store.get("actions", action_id) is None:
            driver.post("/incidents/INC-0417/actions", {"action_id": action_id, "text": text, "owner": "dana"})
        wait_for(settled(action_id), name=f"{action_id} contract") if remote else None
    state1, state2 = action_state("ACT-0417-1"), action_state("ACT-0417-2")
    check("contracts derived (both actions OPEN)", state1 is ActionState.OPEN and state2 is ActionState.OPEN,
          f"{state1}, {state2}")
    contract1 = store.get("actions", "ACT-0417-1").contract
    if contract1:
        training_reqs = [r for r in contract1.requirements if r.investigator == "training"]
        check("ACT-0417-1 contract demands training rev C",
              bool(training_reqs) and training_reqs[0].params.min_revision == "C",
              str([ (r.investigator, getattr(r.params, 'min_revision', None)) for r in contract1.requirements ]))

    print("== 2. Claim ACT-0417-1 against phase-1 data -> expect REJECTED ==")
    driver.post("/actions/ACT-0417-1/claim", {"claimed_by": "dana"})
    state = wait_for(settled("ACT-0417-1"), name="verdict 1") if remote else action_state("ACT-0417-1")
    action = store.get("actions", "ACT-0417-1")
    check("claim REJECTED on phase-1 evidence", state is ActionState.REJECTED, str(state))
    gap_operators = {f"OP-3{i:02d}" for i in range(7, 15)}
    gap_text = " ".join(action.verdict.gaps_for_owner) if action.verdict else ""
    run = store.get("verification_runs", action.current_claim_id)
    report_text = gap_text + " ".join(
        g.description + " ".join(g.subject_ids) for r in (run.reports if run else []) for g in r.gaps
    )
    named = {op for op in gap_operators if op in report_text}
    check("gaps name the 8 non-compliant operators", named == gap_operators,
          f"named {sorted(named)}")
    if run:
        fetched = {rid for call in run.tool_calls for rid in call.record_ids}
        cited = {rid for r in run.reports for f in r.findings for rid in f.record_ids}
        check("all citations resolve to fetched records", cited <= fetched,
              f"{len(cited)} cited / {len(fetched)} fetched")

    print("== 3. Seed phase 2 (training completed) and reclaim -> VERIFIED ==")
    import scripts.seed_bigquery as seed

    seed_anchor = datetime.now(UTC).date()
    from evidence.bq import client as bq_client, dataset_path
    from app.config import get_settings

    bq_client().query(
        f"DELETE FROM `{dataset_path(get_settings().bq_dataset_lms)}.training_records` WHERE record_id LIKE 'TR-P2-%'"
    ).result()
    seed.load("training_records", seed.phase2_rows(seed_anchor), truncate=False)
    driver.post("/actions/ACT-0417-1/claim", {"claimed_by": "dana"})
    state = wait_for(settled("ACT-0417-1"), name="verdict 2") if remote else action_state("ACT-0417-1")
    check("reclaim VERIFIED on phase-2 evidence", state is ActionState.VERIFIED, str(state))

    print("== 4. Claim ACT-0417-2 (documents) -> VERIFIED; incident WATCHING ==")
    driver.post("/actions/ACT-0417-2/claim", {"claimed_by": "sam"})
    state = wait_for(settled("ACT-0417-2"), name="verdict 3") if remote else action_state("ACT-0417-2")
    check("documents claim VERIFIED", state is ActionState.VERIFIED, str(state))
    incident_state = store.get("incidents", "INC-0417").state
    check("incident WATCHING", incident_state is IncidentState.WATCHING, str(incident_state))

    if args.recurrence:
        print("== 4b. Recurrence: create INC-0442 live ==")
        driver.post("/incidents", {
            "incident_id": "INC-0442",
            "title": "Cardio-Set 12 tubing detaching at connector",
            "description": "New complaints of the luer fitting coming loose from Cardio-Set 12 during infusion on line L3.",
            "product_id": "P-2201", "line_id": "L3", "sop_ids": "SOP-117",
        })
        if remote:
            wait_for(lambda: store.get("incidents", "INC-0417").state is IncidentState.REOPENED or None,
                     name="recurrence reopen")
        linked = store.get("incidents", "INC-0442").linked_incident_ids
        check("recurrence linked to INC-0417", "INC-0417" in linked, str(linked))
        # put INC-0417 back to WATCHING for the effectiveness demo (human adds no action here;
        # demo continues on the effectiveness path)
        print("  note: INC-0417 is now REOPENED by recurrence; effectiveness steps below "
              "expect WATCHING. Run without --recurrence for the full effectiveness path.")
        return finish()

    print("== 5. Simulate day-30 -> PASS ==")
    driver.post("/incidents/INC-0417/simulate-check", {"window_days": "30"})
    d30 = wait_for(lambda: (c := store.get("effectiveness_checks", "INC-0417-d30")) and c.state in
                   (CheckState.PASS, CheckState.FAIL, CheckState.SKIPPED) and c or None,
                   name="d30 check") if remote else store.get("effectiveness_checks", "INC-0417-d30")
    check("day-30 check PASS", d30 is not None and d30.state is CheckState.PASS,
          d30.result_detail if d30 else "no check doc")

    print("== 6. Simulate day-60 -> FAIL -> REOPENED + approval ==")
    driver.post("/incidents/INC-0417/simulate-check", {"window_days": "60"})
    d60 = wait_for(lambda: (c := store.get("effectiveness_checks", "INC-0417-d60")) and c.state in
                   (CheckState.PASS, CheckState.FAIL, CheckState.SKIPPED) and c or None,
                   name="d60 check") if remote else store.get("effectiveness_checks", "INC-0417-d60")
    check("day-60 check FAIL", d60 is not None and d60.state is CheckState.FAIL,
          d60.result_detail if d60 else "no check doc")
    incident_state = store.get("incidents", "INC-0417").state
    check("incident REOPENED", incident_state is IncidentState.REOPENED, str(incident_state))
    def pending_approvals():
        found = [a for a in store.list("approvals", incident_id="INC-0417")
                 if a.state is ApprovalState.PENDING]
        return found or None

    # Remote: the containment drafter is an async LLM call, so the approval lands
    # a little after the incident flips to REOPENED.
    approvals = (wait_for(pending_approvals, name="containment approval") if remote
                 else pending_approvals()) or []
    check("containment approval PENDING", len(approvals) == 1,
          f"{len(approvals)} pending")

    print("== 7. Approve containment -> HOLD_PLACED ==")
    if approvals:
        driver.post(f"/approvals/{approvals[0].approval_id}/decide",
                    {"decision": "APPROVED", "by": "dana", "note": "contain now"})
        events = store.list_events("INC-0417")
        placed = any(e.type is EventType.HOLD_PLACED for e in events)
        check("HOLD_PLACED event recorded", placed)

    return finish()


def finish() -> int:
    print("\n==== DEMO CHECKLIST ====")
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(f"  [{'x' if ok else ' '}] {name}")
    print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
