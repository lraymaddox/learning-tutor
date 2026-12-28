"""Credentials for the single-user, loopback-only provider connections."""
import asyncio
import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx
import jwt

ORIGIN = "http://127.0.0.1:8080"
PROVIDERS = ("chatgpt", "openrouter-connected")
COOKIE = "tutor_provider_attempt"
ATTEMPT_AGE = 600
OPENAI_ISSUER = "https://auth.openai.com"
OPENAI_RESOURCE = "https://api.openai.com/v1"
OPENAI_DISCOVERY = f"{OPENAI_ISSUER}/.well-known/openid-configuration"
OPENAI_TOKEN = f"{OPENAI_ISSUER}/api/accounts/oauth/token"
PLAN_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
REGISTER = "dynamic_agent_client"


class ConnectionError(Exception):
    pass


class PlanPermissionError(ConnectionError):
    pass


@dataclass(frozen=True)
class Attempt:
    provider: str
    state: str
    browser: str
    verifier: str
    nonce: str
    account: str | None
    expires: float

    @property
    def callback(self):
        return f"{ORIGIN}/api/connections/{self.provider}/callback"


_pending: Attempt | None = None
_lock = asyncio.Lock()


def _file():
    return Path(os.environ.get("DATA_DIR", "./data")) / "connections" / "credentials.json"


def _load():
    try:
        return json.loads(_file().read_text())
    except FileNotFoundError:
        return {"host_id": None, "active": None, "accounts": {}, "openrouter": None}
    except (OSError, ValueError):
        raise ConnectionError("The local connection store could not be read.") from None


def _save(store):
    path = _file()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump(store, handle)
                handle.flush()
                os.fsync(handle.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    except OSError:
        raise ConnectionError("The local connection store could not be updated.") from None


def status():
    store = _load()
    return {
        "chatgpt": {
            "active": store["active"],
            "accounts": [
                {"id": identifier, "label": record["label"], "connected": bool(record.get("access_token"))}
                for identifier, record in store["accounts"].items()
            ],
        },
        "openrouter": {"connected": bool(store["openrouter"])},
    }


def selected_account(provider):
    store = _load()
    if provider == "chatgpt":
        return store["active"]
    record = store["openrouter"]
    return record["id"] if record else None


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


async def begin(provider, account=None):
    global _pending
    async with _lock:
        store = _load()
        if account is not None and (provider != "chatgpt" or account not in store["accounts"]):
            raise ConnectionError("That saved account is not available.")
        if provider == "chatgpt" and not store["host_id"]:
            store["host_id"] = f"urn:uuid:{uuid.uuid4()}"
            _save(store)
        attempt = Attempt(provider, secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(32),
                          secrets.token_urlsafe(32), account, time.monotonic() + ATTEMPT_AGE)
        params = {"state": attempt.state, "code_challenge": _challenge(attempt.verifier),
                  "code_challenge_method": "S256"}
        if provider == "chatgpt":
            params.update(client_id=store["accounts"][account]["client_id"] if account else REGISTER,
                          ext_agent_host_id=store["host_id"], response_type="code", nonce=attempt.nonce,
                          scope="openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
                          redirect_uri=attempt.callback, resource=OPENAI_RESOURCE)
            if account is None:
                params["agent_name_hint"] = "Learning Tutor"
            url = f"{OPENAI_ISSUER}/api/accounts/authorize"
        else:
            params.update(callback_url=attempt.callback, key_label="Learning Tutor")
            url = "https://openrouter.ai/auth"
        _pending = attempt
        return f"{url}?{urlencode(params)}", attempt.browser


def _same(expected, supplied):
    return bool(supplied and supplied.isascii() and secrets.compare_digest(expected, supplied))


async def finish(provider, state, browser, code, error, issued_client):
    global _pending
    async with _lock:
        attempt = _pending
        if (not attempt or attempt.provider != provider or time.monotonic() >= attempt.expires
                or not _same(attempt.browser, browser)):
            return "expired"
        if provider == "openrouter-connected" and not code and not state:
            _pending = None
            return "cancelled"
        if not _same(attempt.state, state):
            return "expired"
        _pending = None
        if error or not code:
            return "cancelled"
        store = _load()
        async with httpx.AsyncClient(timeout=20) as client:
            if provider == "chatgpt":
                await _finish_chatgpt(client, store, attempt, code, issued_client)
            else:
                response = await client.post("https://openrouter.ai/api/v1/auth/keys",
                                             json={"code": code, "code_verifier": attempt.verifier,
                                                   "code_challenge_method": "S256"})
                response.raise_for_status()
                key = response.json()["key"]
                if not isinstance(key, str) or not key.strip():
                    raise ValueError("Missing inference key.")
                store["openrouter"] = {"id": str(uuid.uuid4()), "key": key}
        _save(store)
        return "connected"


async def _openai_metadata(client):
    response = await client.get(OPENAI_DISCOVERY)
    response.raise_for_status()
    return response.json()


async def _tokens(client, client_id, **grant):
    return await client.post(OPENAI_TOKEN, data={"client_id": client_id, "resource": OPENAI_RESOURCE, **grant})


async def _finish_chatgpt(client, store, attempt, code, issued_client):
    previous = store["accounts"].get(attempt.account)
    client_id = previous["client_id"] if previous else issued_client
    if not client_id or client_id == REGISTER or (issued_client and issued_client != client_id):
        raise ConnectionError("OpenAI did not return the expected client registration.")
    response = await _tokens(client, client_id, grant_type="authorization_code", code=code,
                             code_verifier=attempt.verifier, redirect_uri=attempt.callback)
    response.raise_for_status()
    tokens = response.json()
    id_token = tokens["id_token"]
    jwks_url = (await _openai_metadata(client))["jwks_uri"]
    if jwks_url != f"{OPENAI_ISSUER}/.well-known/jwks.json":
        raise ValueError("Unexpected OpenAI key endpoint.")
    keys = await client.get(jwks_url)
    keys.raise_for_status()
    kid = jwt.get_unverified_header(id_token)["kid"]
    signing_key = next((key for key in jwt.PyJWKSet.from_dict(keys.json()).keys if key.key_id == kid), None)
    if signing_key is None or signing_key.algorithm_name != "RS256":
        raise ValueError("No matching OpenAI signing key.")
    identity = jwt.decode(id_token, signing_key.key, algorithms=["RS256"], audience=client_id,
                          issuer=OPENAI_ISSUER, options={"require": ["exp", "iss", "aud", "sub", "nonce"]})
    if (identity["nonce"] != attempt.nonce
            or (previous and identity["sub"] != previous["subject"])):
        raise ValueError("Unexpected OpenAI identity.")
    match = next((identifier for identifier, record in store["accounts"].items()
                  if record["client_id"] == client_id and record["subject"] == identity["sub"]), None)
    account = attempt.account or match or str(uuid.uuid4())
    label = f"{identity.get('email') or identity.get('name') or 'ChatGPT account'} · {account[:8]}"
    store["accounts"][account] = {
        "client_id": client_id, "subject": identity["sub"], "label": label, "id_token": id_token,
        **_session(tokens),
    }
    store["active"] = account


def _session(tokens, old_scopes=""):
    scopes = tokens.get("scope", old_scopes)
    if not PLAN_SCOPES.issubset(scopes.split()):
        raise PlanPermissionError("ChatGPT plan use was not authorized. Check your plan and consent, then reconnect.")
    access, refresh = tokens["access_token"], tokens["refresh_token"]
    lifetime = int(tokens["expires_in"])
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh or lifetime <= 0:
        raise ValueError("Incomplete OpenAI session.")
    return {"access_token": access, "refresh_token": refresh, "scopes": scopes, "expires": time.time() + lifetime}


async def credential(provider, account=None):
    async with _lock:
        store = _load()
        if provider == "openrouter-connected":
            record = store["openrouter"]
            if not record or (account is not None and record["id"] != account):
                raise ConnectionError("Connect the selected OpenRouter account in Models, or explicitly restart with a new selection.")
            return record["key"]
        active = store["active"]
        if account is not None and active != account:
            raise ConnectionError("Select the original ChatGPT account in Models, or explicitly restart with a new selection.")
        record = store["accounts"].get(active)
        if not record or not record.get("access_token"):
            raise ConnectionError("Sign in with ChatGPT on the Models page.")
        if record["expires"] > time.time() + 60:
            return record["access_token"]
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await _tokens(client, record["client_id"], grant_type="refresh_token",
                                         refresh_token=record["refresh_token"])
                response.raise_for_status()
            record.update(_session(response.json(), record["scopes"]))
            _save(store)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            raise ConnectionError("ChatGPT plan access could not be renewed. Reconnect in Models.") from None
        return record["access_token"]


async def disconnect(provider):
    global _pending
    async with _lock:
        if _pending and _pending.provider == provider:
            _pending = None
        store = _load()
        if provider == "openrouter-connected":
            store["openrouter"] = None
            _save(store)
            return True
        record = store["accounts"].get(store["active"])
        if not record:
            return True
        store["active"] = None
        refresh = record.get("refresh_token")
        for key in ("access_token", "refresh_token", "id_token", "expires", "scopes"):
            record.pop(key, None)
        _save(store)
        if not refresh:
            return True
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                url = (await _openai_metadata(client))["revocation_endpoint"]
                if url != f"{OPENAI_ISSUER}/api/accounts/oauth/revoke":
                    return False
                for attempt in range(2):
                    try:
                        response = await client.post(url, data={"client_id": record["client_id"],
                                                               "token": refresh, "token_type_hint": "refresh_token"})
                        if response.status_code < 500:
                            return response.status_code == 200
                    except httpx.RequestError:
                        pass
                    if attempt == 0:
                        await asyncio.sleep(1)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
        return False
