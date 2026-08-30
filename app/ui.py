"""HTML UI routes: forms -> store writes + job enqueue -> redirect. HTTP only."""

from __future__ import annotations

import secrets
import uuid
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from domain.models import (
    Action,
    ActionState,
    EventType,
    Incident,
    IncidentState,
    VerificationRun,
)
from domain.transitions import IllegalTransition, transition
from infra.clock import now
from store import get_store
from workflows.approvals import AlreadyDecided, decide_approval
from workflows.common import emit_event, enqueue_job
from workflows.effectiveness import latest_verified_at
from workflows.verify import maybe_start_watching

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

_basic = HTTPBasic(auto_error=False)


def require_ui_auth(request: Request, credentials: HTTPBasicCredentials | None = Depends(_basic)) -> None:
    """Basic auth, enabled only when UI_USER and UI_PASSWORD are both set."""
    settings = get_settings()
    if not (settings.ui_user and settings.ui_password):
        return
    if credentials is not None and (
        secrets.compare_digest(credentials.username, settings.ui_user)
        and secrets.compare_digest(credentials.password, settings.ui_password)
    ):
        return
    raise HTTPException(
        status_code=401,
        detail="authentication required",
        headers={"WWW-Authenticate": "Basic"},
    )


guarded = APIRouter(dependencies=[Depends(require_ui_auth)])


@guarded.get("/", response_class=HTMLResponse)
async def home(request: Request):
    store = get_store()
    incidents = store.list("incidents")
    incidents.sort(key=lambda i: i.incident_id)
    inconclusive = store.list("actions", state=ActionState.INCONCLUSIVE)
    pending_approvals = store.list("approvals", state="PENDING")
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "incidents": incidents,
            "inconclusive_actions": inconclusive,
            "pending_approvals": pending_approvals,
            "demo_mode": get_settings().demo_mode,
        },
    )


@guarded.get("/incidents/{incident_id}", response_class=HTMLResponse)
async def incident_page(request: Request, incident_id: str):
    store = get_store()
    incident = store.get("incidents", incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="unknown incident")
    actions = store.list("actions", incident_id=incident_id)
    actions.sort(key=lambda a: a.action_id)
    checks = store.list("effectiveness_checks", incident_id=incident_id)
    checks.sort(key=lambda c: c.window_days)
    approvals = store.list("approvals", incident_id=incident_id)
    events = store.list_events(incident_id)
    return templates.TemplateResponse(
        request,
        "incident.html",
        {
            "incident": incident,
            "actions": actions,
            "checks": checks,
            "approvals": approvals,
            "events": events,
            "demo_mode": get_settings().demo_mode,
        },
    )


@guarded.post("/incidents")
async def create_incident(
    title: str = Form(...),
    description: str = Form(...),
    product_id: str = Form(...),
    line_id: str = Form(...),
    sop_ids: str = Form(""),
    incident_id: str = Form(""),
):
    store = get_store()
    incident_id = incident_id.strip() or f"INC-{uuid.uuid4().hex[:4].upper()}"
    if store.get("incidents", incident_id) is not None:
        raise HTTPException(status_code=409, detail=f"incident {incident_id} exists")
    incident = Incident(
        incident_id=incident_id,
        title=title.strip(),
        description=description.strip(),
        product_id=product_id.strip(),
        line_id=line_id.strip(),
        sop_ids=[s.strip() for s in sop_ids.split(",") if s.strip()],
        opened_at=now(),
    )
    store.put("incidents", incident)
    emit_event(
        store, incident_id=incident_id, type=EventType.INCIDENT_CREATED,
        summary=f"Incident {incident_id} created: {incident.title}",
        actor="human:ui", event_id=f"EV-created-{incident_id}",
    )
    await enqueue_job(
        "/jobs/derive-incident-plan", {"incident_id": incident_id},
        task_name=f"plan-{incident_id}-1",
    )
    await enqueue_job(
        "/jobs/recurrence-check", {"incident_id": incident_id},
        task_name=f"recur-{incident_id}",
    )
    return RedirectResponse(f"/incidents/{incident_id}", status_code=303)


@guarded.post("/incidents/{incident_id}/actions")
async def create_action(
    incident_id: str,
    text: str = Form(...),
    owner: str = Form(...),
    action_id: str = Form(""),
):
    store = get_store()
    incident = store.get("incidents", incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="unknown incident")
    action_id = action_id.strip() or f"ACT-{uuid.uuid4().hex[:6].upper()}"
    if store.get("actions", action_id) is not None:
        raise HTTPException(status_code=409, detail=f"action {action_id} exists")
    action = Action(action_id=action_id, incident_id=incident_id, text=text.strip(), owner=owner.strip())
    stored = store.put("actions", action)
    emit_event(
        store, incident_id=incident_id, action_id=action_id, type=EventType.ACTION_CREATED,
        summary=f"Action {action_id} created: {action.text}", actor=f"human:{action.owner}",
        event_id=f"EV-act-created-{action_id}",
    )
    if incident.state is IncidentState.REOPENED:
        def back_to_open(txn):
            current = txn.get("incidents", incident_id)
            if current.state is IncidentState.REOPENED:
                transition(current, IncidentState.OPEN, "human added action after reopen")
                txn.put("incidents", current)

        store.transaction(back_to_open)
    await enqueue_job(
        "/jobs/derive-action-contract", {"action_id": action_id},
        task_name=f"contract-{action_id}-{stored.version}",
    )
    return RedirectResponse(f"/actions/{action_id}", status_code=303)


@guarded.get("/actions/{action_id}", response_class=HTMLResponse)
async def action_page(request: Request, action_id: str):
    store = get_store()
    action = store.get("actions", action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="unknown action")
    run = store.get("verification_runs", action.current_claim_id) if action.current_claim_id else None
    return templates.TemplateResponse(
        request,
        "action.html",
        {"action": action, "run": run, "demo_mode": get_settings().demo_mode},
    )


@guarded.post("/actions/{action_id}/claim")
async def claim_action(action_id: str, claimed_by: str = Form(...)):
    store = get_store()
    action = store.get("actions", action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="unknown action")
    if action.contract is None:
        raise HTTPException(status_code=409, detail="action has no evidence contract yet")
    claim_id = f"CLM-{uuid.uuid4().hex[:10]}"

    def claim(txn):
        current = txn.get("actions", action_id)
        if current.state not in (ActionState.OPEN, ActionState.REJECTED):
            raise HTTPException(
                status_code=409,
                detail=f"action is {current.state}; only OPEN or REJECTED can be claimed",
            )
        transition(current, ActionState.CLAIMED, f"claimed by {claimed_by}")
        current.current_claim_id = claim_id
        txn.put("actions", current)
        txn.put(
            "verification_runs",
            VerificationRun(
                claim_id=claim_id, action_id=action_id, incident_id=current.incident_id,
                contract_snapshot=current.contract,
            ),
        )

    store.transaction(claim)
    emit_event(
        store, incident_id=action.incident_id, action_id=action_id, run_id=claim_id,
        type=EventType.CLAIMED,
        summary=f"{claimed_by} marked {action_id} complete; verification queued",
        actor=f"human:{claimed_by}", event_id=f"EV-claimed-{claim_id}",
    )
    await enqueue_job(
        "/jobs/verify-claim", {"action_id": action_id, "claim_id": claim_id},
        task_name=f"verify-{claim_id}",
    )
    return RedirectResponse(f"/actions/{action_id}", status_code=303)


@guarded.post("/actions/{action_id}/resolve")
async def resolve_action(
    action_id: str,
    decision: str = Form(...),
    note: str = Form(""),
    by: str = Form(...),
):
    if decision not in ("VERIFIED", "REJECTED"):
        raise HTTPException(status_code=400, detail="decision must be VERIFIED or REJECTED")
    store = get_store()
    action = store.get("actions", action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="unknown action")

    def resolve(txn):
        current = txn.get("actions", action_id)
        try:
            transition(current, ActionState(decision), f"human resolution by {by}")
        except IllegalTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if current.state is ActionState.VERIFIED:
            current.verified_at = now()
        txn.put("actions", current)

    store.transaction(resolve)
    emit_event(
        store, incident_id=action.incident_id, action_id=action_id,
        type=EventType.HUMAN_RESOLVED,
        summary=f"{by} resolved {action_id} as {decision}" + (f": {note}" if note else ""),
        actor=f"human:{by}", detail={"decision": decision, "note": note},
        event_id=f"EV-resolved-{action_id}-{action.version}",
    )
    if decision == "VERIFIED":
        await maybe_start_watching(store, action.incident_id)
    return RedirectResponse(f"/actions/{action_id}", status_code=303)


@guarded.post("/actions/{action_id}/cancel")
async def cancel_action(action_id: str, by: str = Form(...)):
    store = get_store()
    action = store.get("actions", action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="unknown action")

    def cancel(txn):
        current = txn.get("actions", action_id)
        try:
            transition(current, ActionState.CANCELLED, f"cancelled by {by}")
        except IllegalTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        txn.put("actions", current)

    store.transaction(cancel)
    emit_event(
        store, incident_id=action.incident_id, action_id=action_id, type=EventType.CANCELLED,
        summary=f"{by} cancelled {action_id}", actor=f"human:{by}",
        event_id=f"EV-cancelled-{action_id}",
    )
    return RedirectResponse(f"/actions/{action_id}", status_code=303)


@guarded.post("/incidents/{incident_id}/simulate-check")
async def simulate_check(incident_id: str, window_days: int = Form(...)):
    store = get_store()
    incident = store.get("incidents", incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="unknown incident")
    if window_days not in (30, 60, 90):
        raise HTTPException(status_code=400, detail="window_days must be 30, 60 or 90")
    verified_at = latest_verified_at(store, incident_id)
    if verified_at is None:
        raise HTTPException(status_code=409, detail="no verified action; nothing to watch")
    from datetime import timedelta

    as_of = verified_at + timedelta(days=window_days)
    await enqueue_job(
        "/jobs/effectiveness-check",
        {"incident_id": incident_id, "window_days": window_days, "as_of": as_of.isoformat()},
        task_name=f"check-{incident_id}-d{window_days}",
    )
    return RedirectResponse(f"/incidents/{incident_id}", status_code=303)


@guarded.post("/approvals/{approval_id}/decide")
async def approval_decide(
    approval_id: str,
    decision: str = Form(...),
    note: str = Form(""),
    by: str = Form(...),
):
    try:
        await decide_approval(approval_id, decision, note, by)
    except AlreadyDecided as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    store = get_store()
    approval = store.get("approvals", approval_id)
    return RedirectResponse(f"/incidents/{approval.incident_id}", status_code=303)


@guarded.get("/runs/{claim_id}")
async def run_page(request: Request, claim_id: str, format: str = "json"):
    store = get_store()
    run = store.get("verification_runs", claim_id)
    if run is None:
        raise HTTPException(status_code=404, detail="unknown run")
    if format == "html":
        fetched = {rid for call in run.tool_calls for rid in call.record_ids}
        cited = {rid for r in run.reports for f in r.findings for rid in f.record_ids}
        return templates.TemplateResponse(
            request,
            "run.html",
            {"run": run, "fetched_count": len(fetched), "cited_count": len(cited)},
        )
    return JSONResponse(run.model_dump(mode="json"))


@guarded.get("/agents", response_class=HTMLResponse)
async def agents_page(request: Request):
    settings = get_settings()
    registry = yaml.safe_load(
        (Path(__file__).parent.parent / "agents" / "registry.yaml").read_text()
    )
    for card in registry["agents"]:
        card["model"] = getattr(settings, card["model_key"])
    return templates.TemplateResponse(request, "agents.html", {"agents": registry["agents"]})


router.include_router(guarded)
