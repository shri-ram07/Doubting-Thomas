"""Cloud Tasks job routes: auth -> workflow. No business logic here.

Responses: 200 done/no-op; 400 bad payload (dropped); 401 unauthenticated;
5xx unexpected (Cloud Tasks retries, max 3).
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.config import get_settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/jobs")


def verify_job_auth(request: Request) -> None:
    """Cloud Tasks OIDC token (audience = SERVICE_URL), or X-Job-Secret fallback."""
    settings = get_settings()
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        try:
            import google.auth.transport.requests
            from google.oauth2 import id_token

            id_token.verify_oauth2_token(
                authorization.removeprefix("Bearer "),
                google.auth.transport.requests.Request(),
                audience=settings.service_url,
            )
            return
        except Exception as exc:
            log.warning("job OIDC verification failed: %s", exc)
            raise HTTPException(status_code=401, detail="invalid OIDC token") from exc
    if settings.job_secret and request.headers.get("X-Job-Secret") == settings.job_secret:
        return
    raise HTTPException(status_code=401, detail="job auth required")


class IncidentJob(BaseModel):
    incident_id: str


class ActionJob(BaseModel):
    action_id: str


class VerifyJob(BaseModel):
    action_id: str
    claim_id: str


class CheckJob(BaseModel):
    incident_id: str
    window_days: int
    as_of: datetime


def _bad_payload(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.post("/derive-incident-plan")
async def derive_incident_plan_job(body: IncidentJob, request: Request) -> dict:
    verify_job_auth(request)
    from workflows.plan import derive_incident_plan

    try:
        return {"result": await derive_incident_plan(body.incident_id)}
    except ValueError as exc:
        raise _bad_payload(exc) from exc


@router.post("/derive-action-contract")
async def derive_action_contract_job(body: ActionJob, request: Request) -> dict:
    verify_job_auth(request)
    from workflows.contract import derive_action_contract

    try:
        return {"result": await derive_action_contract(body.action_id)}
    except ValueError as exc:
        raise _bad_payload(exc) from exc


@router.post("/verify-claim")
async def verify_claim_job(body: VerifyJob, request: Request) -> dict:
    verify_job_auth(request)
    from workflows.verify import verify_claim

    try:
        return {"result": await verify_claim(body.action_id, body.claim_id)}
    except ValueError as exc:
        raise _bad_payload(exc) from exc


@router.post("/effectiveness-check")
async def effectiveness_check_job(body: CheckJob, request: Request) -> dict:
    verify_job_auth(request)
    from workflows.effectiveness import run_effectiveness_check

    try:
        return {
            "result": await run_effectiveness_check(body.incident_id, body.window_days, body.as_of)
        }
    except ValueError as exc:
        raise _bad_payload(exc) from exc


@router.post("/recurrence-check")
async def recurrence_check_job(body: IncidentJob, request: Request) -> dict:
    verify_job_auth(request)
    from workflows.recurrence import check_recurrence

    try:
        return {"result": await check_recurrence(body.incident_id)}
    except ValueError as exc:
        raise _bad_payload(exc) from exc
