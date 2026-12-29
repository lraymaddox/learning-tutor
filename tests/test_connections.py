import asyncio
import json
import stat
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import connections, db, main, providers

ROOT = "/api/connections"
ORIGIN = connections.ORIGIN
ORIGIN_HEADER = {"Origin": ORIGIN}


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(connections, "_pending", None)
    monkeypatch.setattr(connections, "_lock", asyncio.Lock())
    return TestClient(main.app, base_url=ORIGIN, follow_redirects=False)


@pytest.fixture
def transport(monkeypatch):
    client = httpx.AsyncClient

    def install(handler):
        monkeypatch.setattr(httpx, "AsyncClient",
                            lambda **options: client(transport=httpx.MockTransport(handler), **options))

    return install


def start(browser, provider, account=None):
    response = browser.post(f"{ROOT}/{provider}/start", headers=ORIGIN_HEADER, json={"account": account})
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=lax" in response.headers["set-cookie"]
    assert response.headers["cache-control"] == "no-store"
    return parse_qs(urlsplit(response.json()["url"]).query)


def test_openrouter_callback_is_browser_bound_and_single_use(local, transport):
    calls = []
    pending = start(local, "openrouter-connected")
    callback = ROOT + "/openrouter-connected/callback"
    assert pending["callback_url"] == [ORIGIN + callback]
    assert pending["code_challenge_method"] == ["S256"]

    def exchange(request):
        calls.append(request)
        assert str(request.url) == "https://openrouter.ai/api/v1/auth/keys"
        body = json.loads(request.content)
        assert body["code"] == "fixture-code"
        assert connections._challenge(body["code_verifier"]) == pending["code_challenge"][0]
        return httpx.Response(200, json={"key": "fixture-openrouter-key"})

    transport(exchange)
    params = {"state": pending["state"][0], "code": "fixture-code"}
    other = TestClient(main.app, base_url=ORIGIN, follow_redirects=False)
    assert other.get(callback, params=params).headers["location"].endswith("/expired")
    assert local.get(callback, params={**params, "state": "wrong-state"}).headers["location"].endswith("/expired")
    result = local.get(callback, params=params)
    assert result.headers["location"] == "/#/models/openrouter-connected/connected"
    assert result.headers["referrer-policy"] == "no-referrer"
    assert local.get(callback, params=params).headers["location"].endswith("/expired")
    assert len(calls) == 1

    start(local, "openrouter-connected")
    assert local.get(callback).headers["location"].endswith("/cancelled")
    assert len(calls) == 1
    status = other.get(ROOT)
    assert status.json()["openrouter"] == {"connected": True}
    assert "fixture-openrouter-key" not in status.text
    assert stat.S_IMODE(connections._file().stat().st_mode) == 0o600
    assert asyncio.run(connections.credential("openrouter-connected")) == "fixture-openrouter-key"
    assert local.delete(ROOT + "/openrouter-connected", headers=ORIGIN_HEADER).status_code == 200
    assert not local.get(ROOT).json()["openrouter"]["connected"]


def test_connection_routes_require_canonical_origin_and_reject_cross_site_writes(local):
    path = ROOT + "/chatgpt/start"
    assert local.post(path, json={}).status_code == 403
    assert local.post(path, headers={"Origin": "https://example.test"}, json={}).status_code == 403
    assert local.get(ROOT, headers={"Host": "localhost:8080"}).status_code == 403
    assert local.get(ROOT, headers={"Host": "example.test"}).status_code == 400
    assert local.post("/api/lessons", headers={"Origin": "https://example.test"}, data={"url": "http://example.test"}).status_code == 403


@pytest.fixture
def signing_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return key, {**jwk, "kid": "test-signing-key", "alg": "RS256"}


def test_chatgpt_reauthorization_refresh_rotation_and_local_signout(local, transport, signing_key):
    key, jwk = signing_key
    discovery = {"jwks_uri": "https://auth.openai.com/.well-known/jwks.json",
                 "revocation_endpoint": "https://auth.openai.com/api/accounts/oauth/revoke"}
    rejected = None
    refreshes = []

    def vendor(request):
        path = request.url.path
        if path.endswith("openid-configuration"):
            return httpx.Response(200, json=discovery)
        if path.endswith("jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        fields = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        assert fields["client_id"] == "oaiapp_fixture"
        if path.endswith("/revoke"):
            assert fields["token"] == "rotated-refresh"
            return httpx.Response(400)
        assert fields["resource"] == "https://api.openai.com/v1"
        if fields["grant_type"] == "refresh_token":
            refreshes.append(fields["refresh_token"])
            return httpx.Response(200, json={"access_token": "rotated-access", "refresh_token": "rotated-refresh",
                                            "expires_in": 3600})
        assert fields["redirect_uri"] == ORIGIN + ROOT + "/chatgpt/callback"
        assert connections._challenge(fields["code_verifier"]) == attempt["code_challenge"][0]
        token = jwt.encode({"sub": "other-subject" if rejected == "identity" else "subject",
                            "nonce": attempt["nonce"][0], "aud": "oaiapp_fixture", "email": "fixture@example.test",
                            "exp": int(time.time()) + 60, "iss": connections.OPENAI_ISSUER},
                           key, algorithm="RS256", headers={"kid": jwk["kid"]})
        return httpx.Response(200, json={"id_token": token, "access_token": "old-access",
                                        "refresh_token": "old-refresh", "expires_in": 1,
                                        "scope": "openid" if rejected == "scope" else " ".join(connections.PLAN_SCOPES)})

    def authorize(**extra):
        return local.get(ROOT + "/chatgpt/callback", params={"state": attempt["state"][0],
                                                             "code": "fixture", **extra}).headers["location"]

    transport(vendor)
    attempt = start(local, "chatgpt")
    assert attempt["client_id"] == ["dynamic_agent_client"]
    assert authorize(client_id="oaiapp_fixture").endswith("/connected")
    account = local.get(ROOT).json()["chatgpt"]["active"]
    assert account
    for rejected, outcome in [("scope", "plan-not-authorized"), ("identity", "failed")]:
        first = attempt
        attempt = start(local, "chatgpt", account)
        assert attempt["client_id"] == ["oaiapp_fixture"]
        assert attempt["ext_agent_host_id"] == first["ext_agent_host_id"]
        assert authorize().endswith("/" + outcome)
        assert local.get(ROOT).json()["chatgpt"]["active"] == account

    async def concurrent_refresh():
        return await asyncio.gather(*(connections.credential("chatgpt", account) for _ in range(2)))

    assert asyncio.run(concurrent_refresh()) == ["rotated-access", "rotated-access"]
    assert refreshes == ["old-refresh"]
    assert "rotated-access" not in local.get(ROOT).text
    result = local.delete(ROOT + "/chatgpt", headers=ORIGIN_HEADER)
    assert result.json() == {"revoked": False}
    status = local.get(ROOT).json()["chatgpt"]
    assert status["active"] is None and status["accounts"][0]["id"] == account and not status["accounts"][0]["connected"]
    assert "rotated-refresh" not in connections._file().read_text()


def test_chatgpt_catalog_and_completed_stream_never_use_openai_api_key(local, transport, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "manual-openai")
    connections._save({"host_id": "host", "active": "id", "openrouter": None, "accounts": {
        "id": {"access_token": "oauth-fixture", "expires": time.time() + 3600},
    }})
    terminal = 'data: {"type":"response.completed","response":{"usage":{"input_tokens":2,"output_tokens":3}}}\r\n\r\n'

    def handler(request):
        assert request.headers["Authorization"] == "Bearer oauth-fixture"
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"models": [{"slug": "available", "display_name": "Available", "visibility": "list"},
                                                       {"slug": "hidden", "visibility": "hide"}]})
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert json.loads(request.content) == {"model": "available", "instructions": "system",
                                               "input": [{"role": "user", "content": "prompt"}],
                                               "store": False, "stream": True}
        return httpx.Response(200, text=': ping\r\n\r\ndata: {"type":"response.output_text.delta",\r\n'
                                       'data: "delta":"text"}\r\n\r\n' + terminal)

    transport(handler)
    assert asyncio.run(providers.list_models("chatgpt", "text")) == [{"id": "available", "name": "Available"}]
    token = providers.lesson_routing.set({"reader": {"provider": "chatgpt", "model": "available", "account": "id"}})
    try:
        text, usage = asyncio.run(providers.complete("reader", "digest", "system", "prompt"))
        assert (text, usage["in_tokens"], usage["out_tokens"]) == ("text", 2, 3)
        terminal = ""
        with pytest.raises(providers.ProviderError, match="before completing"):
            asyncio.run(providers.complete("reader", "digest", "system", "prompt"))
    finally:
        providers.lesson_routing.reset(token)


@pytest.mark.parametrize(("provider", "host", "catalog_path", "credential"), [
    ("grok", "api.grok.com", "/v1/language-models", "env-grok"),
    ("openrouter-connected", "openrouter.ai", "/api/v1/models", "connected-key"),
    ("openrouter", "openrouter.ai", "/api/v1/models", "manual-key"),
])
def test_chat_routes_use_distinct_keys_and_catalogs(local, transport, monkeypatch, provider, host, catalog_path, credential):
    monkeypatch.setenv("XAI_API_KEY", "env-grok")
    monkeypatch.setenv("OPENROUTER_API_KEY", "manual-key")
    connections._save({"openrouter": {"id": "connection-id", "key": "connected-key"}})
    denied = False

    def handler(request):
        assert request.url.host == host and request.headers["Authorization"] == f"Bearer {credential}"
        if request.method == "GET":
            assert request.url.path == catalog_path
            model = {"id": "grok-fixture", "input_modalities": ["text"], "output_modalities": ["text"]}
            return httpx.Response(200, json={"models" if provider == "grok" else "data": [model]})
        assert request.url.path.endswith("/chat/completions")
        body = json.loads(request.content)
        assert body["model"] == "grok-fixture"
        assert ("usage" in body) == (provider != "grok")
        if denied:
            return httpx.Response(402, text="private vendor detail")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                                        "usage": {"cost": 0.01}})

    transport(handler)
    assert asyncio.run(providers.list_models(provider, "text")) == [{"id": "grok-fixture", "name": "grok-fixture"}]
    token = providers.lesson_routing.set({"planner": {"provider": provider, "model": "grok-fixture",
                                                       "account": "connection-id" if provider.endswith("connected") else None}})
    try:
        text, usage = asyncio.run(providers.complete("planner", "plan", "system", "prompt"))
        assert text == "{}" and usage["cost_usd"] == 0.01
        if provider != "openrouter":
            denied = True
            with pytest.raises(providers.ProviderError, match="usage is unavailable") as error:
                asyncio.run(providers.complete("planner", "plan", "system", "prompt"))
            assert "private vendor detail" not in str(error.value)
    finally:
        providers.lesson_routing.reset(token)


def test_openrouter_speech_uses_published_voice_and_preserves_long_text(local, transport):
    connections._save({"openrouter": {"id": "id", "key": "fixture-key"}})
    audio = (Path(__file__).parents[1] / "app/static/sample/narration.mp3").read_bytes()
    chunks = []
    denied = False

    def handler(request):
        assert request.headers["Authorization"] == "Bearer fixture-key"
        if request.method == "GET":
            assert request.url.path.endswith("/audio/speech/models/elevenlabs/eleven-v3")
            return httpx.Response(200, json={"output_modalities": [{"type": "speech", "supported_parameters": {
                "voice": {"type": "enum", "values": ["george"]},
            }}]})
        assert request.url.path == "/api/v1/audio/speech"
        body = json.loads(request.content)
        assert body["model"] == "elevenlabs/eleven-v3" and body["voice"] == "george" and body["response_format"] == "mp3"
        chunks.append(body["input"])
        return httpx.Response(402 if denied else 200, content=audio)

    transport(handler)
    route = {"voice": {"provider": "openrouter-connected", "model": "george", "account": "id"}}
    token = providers.lesson_routing.set(route)
    try:
        sentence = "speech " * 900 + "end."
        data, mime, duration, words, estimated, _ = asyncio.run(providers.speak([sentence]))
        assert len(chunks) == 2 and all(len(chunk) <= 5000 for chunk in chunks)
        assert " ".join(chunks) == sentence
        assert [word["w"] for word in words] == sentence.split()
        assert mime == "audio/mpeg" and duration > 0 and estimated
        assert providers._mp3_seconds(data) == pytest.approx(duration, abs=0.15)
        assert words[-1]["e"] == pytest.approx(duration, abs=0.002)
        denied = True
        with pytest.raises(providers.ProviderError, match="check OpenRouter credits"):
            asyncio.run(providers.speak(["Hello."]))
        route["voice"]["model"] = "not-published"
        with pytest.raises(providers.ProviderError, match="published OpenRouter voice"):
            asyncio.run(providers.speak(["Hello."]))
        assert len(chunks) == 3
    finally:
        providers.lesson_routing.reset(token)


def test_job_routing_refuses_replaced_connection_until_explicit_retry(local, monkeypatch, transport):
    connections._save({"openrouter": {"id": "first", "key": "first-key"}})
    settings = {name: {"provider": "demo"} for name in providers.COMPONENTS}
    settings["reader"] = {"provider": "openrouter-connected", "model": "model"}

    async def get_setting(name, default):
        return settings if name == "components" else default

    monkeypatch.setattr(db, "get_setting", get_setting)
    lesson_id = "1dfda282-5073-4045-a67d-377ea739e2d5"
    row = {"id": lesson_id, "status": "failed", "options": {},
           "state": {"routing": asyncio.run(providers.snapshot()), "plan": {}}}
    assert row["state"]["routing"]["reader"]["account"] == "first"

    async def one(*_):
        return row

    async def save(_, **updates):
        row.update(updates)

    monkeypatch.setattr(db, "one", one)
    monkeypatch.setattr(db, "save_lesson", save)
    monkeypatch.setattr(main.agents, "start", lambda _: None)
    connections._save({"openrouter": {"id": "second", "key": "second-key"}})
    transport(lambda _: pytest.fail("No request should be sent using an account that was not selected"))
    url = f"/api/lessons/{lesson_id}/retry"
    assert local.post(url).status_code == 200
    token = providers.lesson_routing.set(row["state"]["routing"])
    try:
        with pytest.raises(providers.ProviderError, match="selected OpenRouter account"):
            asyncio.run(providers.complete("reader", "digest", "system", "prompt"))
    finally:
        providers.lesson_routing.reset(token)
    row["status"] = "failed"
    assert local.post(url + "?use_current_models=true").status_code == 200
    assert row["state"]["routing"]["reader"]["account"] == "second"
    assert row["state"]["plan"] == {} and "second-key" not in str(row["state"])
