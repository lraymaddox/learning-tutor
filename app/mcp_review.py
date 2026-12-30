"""Local browser API for reviewing MCP submissions before generation."""
import json
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import agents, mcp_submissions, providers

router = APIRouter(prefix="/api/mcp-submissions")


def route_revision(routing):
    return sha256(json.dumps(routing, sort_keys=True).encode()).hexdigest()


@router.get("")
async def pending_submissions():
    return await mcp_submissions.pending()


@router.get("/{submission_id}")
async def review_submission(submission_id: UUID):
    item = await mcp_submissions.inspect(submission_id)
    if not item:
        raise HTTPException(404, "No pending submission.")
    try:
        routing = await providers.snapshot()
    except providers.ProviderError as exc:
        return {**item, "routing_error": str(exc)}
    return {**item, "route_revision": route_revision(routing), "routes": [
        {"component": providers.COMPONENTS[name], **{k: route[k] for k in ("provider", "model", "billing") if k in route}}
        for name, route in routing.items()
    ]}


class Approval(BaseModel):
    route_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


async def decide(submission_id, routing=None):
    try:
        result, queued = await mcp_submissions.decide(submission_id, routing)
    except mcp_submissions.IntakeError as exc:
        raise HTTPException(404 if exc.code == "not_found" else 409, str(exc)) from None
    if queued is not None:
        agents.start(queued)
    return result


@router.post("/{submission_id}/approve")
async def approve_submission(submission_id: UUID, body: Approval):
    try:
        routing = await providers.snapshot()
    except providers.ProviderError as exc:
        raise HTTPException(409, str(exc)) from None
    if body.route_revision != route_revision(routing):
        raise HTTPException(409, "Model settings changed. Reload the submission to review the new provider choices.")
    return await decide(submission_id, routing)


@router.post("/{submission_id}/reject")
async def reject_submission(submission_id: UUID):
    return await decide(submission_id)
