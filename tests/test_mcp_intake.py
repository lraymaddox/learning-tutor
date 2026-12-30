import asyncio
import base64
import io
import json
import os
import socket
import ssl
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app import agents, db, main, mcp_server, mcp_sources, mcp_submissions, providers

SOURCE = "Mangrove roots slow waves. Salt-tolerant trees protect tropical shorelines from erosion."
TOKENS = {"alpha": "a" * 43, "beta": "b" * 43}


def pdf_bytes():
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 10 Tf 10 700 Td (" + (SOURCE.encode() + b" ") * 21 + b") Tj ET")
    page[NameObject("/Contents")] = content
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def submit_input(key, source=None):
    return {"idempotency_key": key, "source": source or {"kind": "text", "text": SOURCE}, "length": "short"}


def test_offline_pdf_parser_accepts_text_and_rejects_unreadable_or_over_limit_pdf():
    assert SOURCE in asyncio.run(mcp_sources.parse_pdf(pdf_bytes()))
    for blob in (b"%PDF-1.7\nunreadable", b"%PDF-" + bytes(mcp_sources.MAX_PDF_BYTES)):
        with pytest.raises(mcp_submissions.IntakeError, match="PDF"):
            asyncio.run(mcp_sources.parse_pdf(blob))


def test_pdf_parser_is_denied_a_network_socket():
    check_socket = (
        "import socket\n"
        "from app.mcp_pdf import restrict_parser\n"
        "restrict_parser()\n"
        "try:\n"
        "    socket.socket()\n"
        "except PermissionError:\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(1)\n"
    )
    subprocess.run([sys.executable, "-c", check_socket], check=True, timeout=5)


def test_arxiv_only_download_rejects_redirect_and_caps_stream(monkeypatch):
    for url in ("https://arxiv.org.example.org/abs/2501.01234", "https://arxiv.org/pdf/2501.01234?other=yes"):
        with pytest.raises(mcp_submissions.IntakeError, match="arXiv ID"):
            mcp_sources.arxiv_id(url)
    assert mcp_sources.arxiv_id("https://arxiv.org/pdf/2501.01234v2.pdf") == "2501.01234v2"
    real_client = httpx.AsyncClient

    class Oversize(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield bytes(mcp_sources.MAX_PDF_BYTES)
            yield b"x"

    async def arxiv(request):
        assert request.url.host == "arxiv.org" and "authorization" not in request.headers
        if request.url.path.endswith("01234"):
            return httpx.Response(302, headers={"Location": "https://example.org/paper.pdf"})
        return httpx.Response(200, stream=Oversize())

    monkeypatch.setattr(mcp_sources.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(arxiv), **kw))
    with pytest.raises(mcp_submissions.IntakeError, match="did not deliver"):
        asyncio.run(mcp_sources.download("2501.01234"))
    with pytest.raises(mcp_submissions.IntakeError, match="8 MiB"):
        asyncio.run(mcp_sources.download("2501.01235"))


def test_per_client_and_global_parser_concurrency(monkeypatch):
    async def exercise():
        arrived, release = asyncio.Event(), asyncio.Event()
        count = 0

        async def blocked(_):
            nonlocal count
            count += 1
            if count == 2:
                arrived.set()
            await release.wait()
            return SOURCE

        async def no_replay(*_):
            return None

        async def saved(*_):
            return {"status": "pending_approval"}

        monkeypatch.setattr(mcp_sources, "parse_pdf", blocked)
        monkeypatch.setattr(mcp_submissions, "replay", no_replay)
        monkeypatch.setattr(mcp_submissions, "save", saved)
        intake = mcp_sources.Intake()
        pdf = {"kind": "pdf", "filename": "paper.pdf", "content_base64": "YQ=="}

        def submit(client, key, source):
            return intake.submit(client, mcp_sources.SubmitInput.model_validate(submit_input(key, source)))

        pending = [asyncio.create_task(submit("alpha", str(i), pdf)) for i in range(2)]
        try:
            await asyncio.wait_for(arrived.wait(), 2)
            for name, source in (("alpha", None), ("beta", pdf)):
                with pytest.raises(mcp_submissions.IntakeError, match="busy"):
                    await submit(name, "blocked", source)
            assert (await submit("beta", "text-slot", None))["status"] == "pending_approval"
        finally:
            release.set()
            await asyncio.gather(*pending)
        assert (await submit("alpha", "freed-slot", None))["status"] == "pending_approval"

    asyncio.run(exercise())


def tls_files(path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
                   .not_valid_after(now + timedelta(hours=1))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                   .sign(key, hashes.SHA256()))
    cert_path, key_path = path / "cert.pem", path / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return cert_path, key_path


@asynccontextmanager
async def serve_mcp(monkeypatch, ssl_files):
    cert, key = ssl_files
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"https://localhost:{listener.getsockname()[1]}"
        monkeypatch.setenv("MCP_PUBLIC_ORIGIN", origin)
        server = uvicorn.Server(uvicorn.Config(mcp_server.create_app(), ssl_certfile=cert, ssl_keyfile=key,
                                              access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        raise RuntimeError("MCP test endpoint failed to start.")
                    await asyncio.sleep(0.01)
            yield origin
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)


@asynccontextmanager
async def session(origin, client, context):
    async with httpx.AsyncClient(verify=context, headers={"Authorization": f"Bearer {TOKENS[client]}"}) as http:
        async with streamable_http_client(origin + "/mcp", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as app:
                await app.initialize()
                yield app


def check(result, *, status=None, code=None):
    value = result.structuredContent
    assert result.isError == (code is not None), result.content
    if code is not None:
        assert value == {"code": code}
    else:
        assert set(value) == {"submission_id", "status"}
        assert value["status"] == status
        return value["submission_id"]


@pytest.mark.skipif(not os.environ.get("TEST_MCP_DATABASE_URL"), reason="requires a disposable PostgreSQL database")
def test_https_mcp_intake_and_local_approval_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_MCP_DATABASE_URL"])
    monkeypatch.setattr(agents, "DATA", tmp_path)
    clients = tmp_path / "clients.json"
    authorized = {name: sha256(token.encode()).hexdigest() for name, token in TOKENS.items()}
    clients.write_text(json.dumps(authorized))
    monkeypatch.setenv("MCP_CLIENTS_FILE", str(clients))
    certs = tls_files(tmp_path)
    context = ssl.create_default_context(cafile=str(certs[0]))
    route = {name: {"provider": "demo", "model": "demo"} for name in providers.COMPONENTS}
    vendor_tasks = []
    complete = providers.complete

    async def track(*args, **kwargs):
        vendor_tasks.append(args[1])
        return await complete(*args, **kwargs)

    async def arxiv_fixture(arxiv):
        assert arxiv == "2501.01234"
        return pdf_bytes()

    monkeypatch.setattr(providers, "complete", track)
    monkeypatch.setattr(mcp_sources, "download", arxiv_fixture)

    async def exercise():
        async with serve_mcp(monkeypatch, certs) as origin:
            url = origin + "/mcp"
            async with httpx.AsyncClient(verify=context) as http:
                assert (await http.post(url)).status_code == 401
                headers = {"authorization": f"Bearer {TOKENS['alpha']}"}
                assert (await http.post(url, headers={**headers, "origin": "https://example.org"})).status_code == 403
                assert (await http.post(url, headers={**headers, "host": "other.invalid"})).status_code == 421
                assert (await http.get(origin + "/api/settings", headers=headers)).status_code == 404

                async def oversized():
                    for _ in range(13):
                        yield b" " * (1024 * 1024)

                assert (await http.post(url, headers=headers, content=oversized())).status_code == 413

            async with session(origin, "alpha", context) as alpha, session(origin, "beta", context) as beta:
                assert {tool.name for tool in (await alpha.list_tools()).tools} == {"submit_lesson", "get_submission_status"}
                assert await db.one("SELECT count(*) AS n FROM lessons") == {"n": 0}
                args = submit_input("text")
                first = check(await alpha.call_tool("submit_lesson", args), status="pending_approval")
                assert check(await alpha.call_tool("submit_lesson", args), status="pending_approval") == first
                check(await alpha.call_tool("submit_lesson", {**args, "title": "different"}), code="conflict")
                check(await beta.call_tool("get_submission_status", {"submission_id": first}), code="not_found")
                check(await alpha.call_tool("submit_lesson", {**args, "other": "not allowed"}), code="invalid_input")
                arxiv_id = check(await alpha.call_tool("submit_lesson", submit_input(
                    "arxiv", {"kind": "arxiv", "reference": "https://arxiv.org/abs/2501.01234"})), status="pending_approval")
                pdf_id = check(await alpha.call_tool("submit_lesson", submit_input(
                    "pdf", {"kind": "pdf", "filename": "paper.pdf", "content_base64": base64.b64encode(pdf_bytes()).decode()})),
                    status="pending_approval")
                await db.q("UPDATE mcp_submissions SET expires_at=now()-interval '1 minute' WHERE id=%s", pdf_id)
                check(await alpha.call_tool("get_submission_status", {"submission_id": pdf_id}), status="expired")
                await mcp_submissions.expire_and_purge()
                assert (await db.one("SELECT source_text FROM mcp_submissions WHERE id=%s", pdf_id))["source_text"] is None
                assert await db.one("SELECT count(*) AS n FROM lessons") == {"n": 0}

                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as local:
                    path = f"/api/mcp-submissions/{first}"
                    assert (await local.post(f"/api/mcp-submissions/{arxiv_id}/reject")).json() == {"status": "rejected"}
                    check(await alpha.call_tool("get_submission_status", {"submission_id": arxiv_id}), status="rejected")
                    assert (await db.one("SELECT source_text FROM mcp_submissions WHERE id=%s", arxiv_id))["source_text"] is None
                    assert not vendor_tasks
                    assert "routing_error" in (await local.get(path)).json()
                    await db.set_setting("components", route)
                    review = (await local.get(path)).json()
                    assert review["source_text"] == SOURCE and len(review["routes"]) == len(route)
                    assert not vendor_tasks
                    await db.set_setting("components", {**route, "reader": {**route["reader"], "model": "other"}})
                    body = {"route_revision": review["route_revision"]}
                    assert (await local.post(path + "/approve", json=body)).status_code == 409
                    assert not vendor_tasks
                    await db.set_setting("components", route)
                    responses = await asyncio.gather(*(local.post(path + "/approve", json=body) for _ in range(3)))
                    assert all(r.status_code == 200 for r in responses)
                    lesson_id = responses[0].json()["lesson_id"]
                    assert all(r.json()["lesson_id"] == lesson_id for r in responses)
                    assert await db.one("SELECT count(*) AS n FROM lessons") == {"n": 1}
                    assert (await db.one("SELECT source_text FROM mcp_submissions WHERE id=%s", first))["source_text"] is None
                    lesson = f"/api/lessons/{lesson_id}"
                    await asyncio.wait_for(agents.RUNNING[lesson_id], 15)
                    check(await alpha.call_tool("get_submission_status", {"submission_id": first}), status="awaiting_review")
                    assert vendor_tasks == ["digest", "plan"]
                    saved_lesson = (await local.get(lesson)).json()
                    assert saved_lesson["options"]["source_kind"] == "text"
                    plan = saved_lesson["plan"]
                    assert (await local.post(lesson + "/approve", json=plan)).status_code == 200
                    await asyncio.wait_for(agents.RUNNING[lesson_id], 20)
                    check(await alpha.call_tool("get_submission_status", {"submission_id": first}), status="ready")

                clients.write_text(json.dumps({"alpha": authorized["alpha"]}))
                async with httpx.AsyncClient(verify=context) as http:
                    denied = await http.post(url, headers={"Authorization": f"Bearer {TOKENS['beta']}"})
                    assert denied.status_code == 401

        async with serve_mcp(monkeypatch, certs) as origin, session(origin, "alpha", context) as alpha:
            check(await alpha.call_tool("get_submission_status", {"submission_id": first}), status="ready")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as local:
                assert (await local.delete(f"/api/lessons/{lesson_id}")).status_code == 200
                assert (await local.post(path + "/approve", json=body)).status_code == 409
            check(await alpha.call_tool("get_submission_status", {"submission_id": first}), status="removed")
            for n in range(mcp_submissions.PENDING_LIMIT):
                key = f"pending-{n}"
                check(await alpha.call_tool("submit_lesson", submit_input(key)), status="pending_approval")
            check(await alpha.call_tool("submit_lesson", submit_input("over-quota")), code="busy")
            await db.q("DELETE FROM mcp_submissions WHERE client_id='alpha'")
            await db.q("DELETE FROM settings WHERE key='components'")

    asyncio.run(exercise())
