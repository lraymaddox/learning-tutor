"""Local browser endpoints for authorization and account status."""
import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import connections

router = APIRouter(prefix="/api/connections")
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _local(request, provider=None, *, mutate=False):
    if provider is not None and provider not in connections.PROVIDERS:
        raise HTTPException(404)
    if (request.headers.get("host") != "127.0.0.1:8080" or request.url.scheme != "http"
            or (mutate and request.headers.get("origin") != connections.ORIGIN)):
        raise HTTPException(403, f"Open Learning Tutor at {connections.ORIGIN} to manage connections.")


@router.get("")
async def status(request: Request):
    _local(request)
    try:
        return JSONResponse(connections.status(), headers=PRIVATE_HEADERS)
    except connections.ConnectionError as exc:
        raise HTTPException(500, str(exc)) from None


class StartIn(BaseModel):
    account: str | None = None


@router.post("/{provider}/start")
async def start(request: Request, provider: str, body: StartIn):
    _local(request, provider, mutate=True)
    try:
        url, browser = await connections.begin(provider, body.account)
    except connections.ConnectionError as exc:
        raise HTTPException(400, str(exc)) from None
    response = JSONResponse({"url": url}, headers=PRIVATE_HEADERS)
    response.set_cookie(connections.COOKIE, browser, max_age=connections.ATTEMPT_AGE,
                        path="/api/connections", httponly=True, samesite="lax")
    return response


@router.get("/{provider}/callback")
async def callback(request: Request, provider: str):
    _local(request, provider)
    query = request.query_params
    try:
        result = await connections.finish(provider, query.get("state"), request.cookies.get(connections.COOKIE),
                                          query.get("code"), query.get("error"), query.get("client_id"))
    except connections.PlanPermissionError:
        result = "plan-not-authorized"
    except (connections.ConnectionError, httpx.HTTPError, jwt.PyJWTError,
            ValueError, KeyError, TypeError, AttributeError, OverflowError):
        result = "failed"
    response = RedirectResponse(f"/#/models/{provider}/{result}", status_code=303, headers=PRIVATE_HEADERS)
    if result != "expired":
        response.delete_cookie(connections.COOKIE, path="/api/connections", httponly=True, samesite="lax")
    return response


@router.delete("/{provider}")
async def disconnect(request: Request, provider: str):
    _local(request, provider, mutate=True)
    try:
        revoked = await connections.disconnect(provider)
    except connections.ConnectionError as exc:
        raise HTTPException(500, str(exc)) from None
    return JSONResponse({"revoked": revoked}, headers=PRIVATE_HEADERS)
