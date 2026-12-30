"""Isolated Streamable HTTP service for authorized lesson intake."""
import hmac
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.routing import Route

from . import db, mcp_submissions
from .mcp_sources import Intake, StatusInput, SubmitInput

MAX_BODY = 12 * 1024 * 1024
MAX_CLIENTS_FILE = 64 * 1024
CLIENT_ID = re.compile(r"[a-zA-Z0-9._-]{1,64}")
TOKEN = re.compile(r"[a-zA-Z0-9_-]{43,128}")
TOKEN_DIGEST = re.compile(r"[0-9a-f]{64}")
LOG = logging.getLogger(__name__)


def load_clients(path):
    with path.open("rb") as file:
        data = file.read(MAX_CLIENTS_FILE + 1)
    clients = json.loads(data) if len(data) <= MAX_CLIENTS_FILE else None
    if not isinstance(clients, dict) or not clients or any(
        not CLIENT_ID.fullmatch(name) or not isinstance(token, str) or not TOKEN_DIGEST.fullmatch(token)
        for name, token in clients.items()
    ) or len(set(clients.values())) != len(clients):
        raise ValueError("Invalid MCP client configuration.")
    return clients


def identity(clients, authorization):
    scheme, _, supplied = authorization.partition(" ")
    if scheme.lower() != "bearer" or not TOKEN.fullmatch(supplied):
        return None
    digest, matched = sha256(supplied.encode("ascii")).hexdigest(), None
    for client, expected in clients.items():
        if hmac.compare_digest(digest, expected):
            matched = client
    return matched


def public_origin(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", url.netloc)
            or (url.port is not None and url.port < 1) or value != f"https://{url.netloc}"):
        raise ValueError("Set MCP_PUBLIC_ORIGIN to the HTTPS origin of the MCP endpoint.")
    return value, url.netloc.lower()


class Endpoint:
    def __init__(self, manager):
        self.manager = manager

    async def __call__(self, scope, receive, send):
        headers = Headers(scope=scope)
        app = scope["app"]
        origin = headers.getlist("origin")
        host = headers.getlist("host")
        if origin and origin != [app.state.origin]:
            response = Response("Unapproved Origin.", status_code=403)
        elif len(host) != 1 or host[0].lower() != app.state.host:
            response = Response("Unapproved Host.", status_code=421)
        else:
            try:
                credentials = await anyio.to_thread.run_sync(load_clients, app.state.clients_path)
            except (OSError, ValueError):
                response = Response("MCP access configuration is unavailable.", status_code=503)
            else:
                auth = headers.getlist("authorization")
                client = identity(credentials, auth[0]) if len(auth) == 1 else None
                if client is not None:
                    scope.setdefault("state", {})["mcp_client"] = client
                    scope["headers"] = [(name, value) for name, value in scope["headers"] if name.lower() != b"authorization"]
                    await self.manager.handle_request(scope, receive, send)
                    return
                response = Response("A valid MCP credential is required.", status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
        await response(scope, receive, send)


def tool_error(code, message):
    return types.CallToolResult(isError=True, structuredContent={"code": code},
                                content=[types.TextContent(type="text", text=message)])


def create_app():
    server = Server("Learning Tutor")
    intake = Intake()
    manager = StreamableHTTPSessionManager(
        server, stateless=True, json_response=True, max_request_body_size=MAX_BODY,
    )

    @server.list_tools()
    async def tools():
        return [
            types.Tool(name="submit_lesson", inputSchema=SubmitInput.model_json_schema(),
                       description="Submit an arXiv paper, PDF, or source text for local human approval."),
            types.Tool(name="get_submission_status", inputSchema=StatusInput.model_json_schema(),
                       description="Check the current status of one of your own lesson submissions.",
                       annotations=types.ToolAnnotations(readOnlyHint=True)),
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        try:
            client = server.request_context.request.state.mcp_client
            if name == "submit_lesson":
                return await intake.submit(client, SubmitInput.model_validate(arguments))
            if name == "get_submission_status":
                return await mcp_submissions.status(client, StatusInput.model_validate(arguments).submission_id)
        except ValidationError:
            return tool_error("invalid_input", "Invalid tool arguments. Check the tool schema.")
        except mcp_submissions.IntakeError as exc:
            return tool_error(exc.code, str(exc))
        except Exception as exc:
            LOG.warning("MCP tool failed (%s).", type(exc).__name__)
            return tool_error("unavailable", "Intake is temporarily unavailable.")
        return tool_error("unknown_tool", "No such tool.")

    @asynccontextmanager
    async def lifespan(app):
        try:
            app.state.origin, app.state.host = public_origin(os.environ.get("MCP_PUBLIC_ORIGIN", ""))
            app.state.clients_path = Path(os.environ["MCP_CLIENTS_FILE"])
            load_clients(app.state.clients_path)
        except (KeyError, OSError, ValueError):
            raise RuntimeError("Configure an HTTPS MCP_PUBLIC_ORIGIN and a valid MCP_CLIENTS_FILE.") from None

        await db.init()
        try:
            async with manager.run(), anyio.create_task_group() as tasks:
                tasks.start_soon(mcp_submissions.maintain)
                yield
                tasks.cancel_scope.cancel()
        finally:
            await db.close()

    app = Starlette(routes=[Route("/mcp", Endpoint(manager))], lifespan=lifespan)
    app.router.redirect_slashes = False
    return app


app = create_app()
