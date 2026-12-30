"""Validation and preparation of remote lesson sources without provider calls."""
import base64
import json
import re
import subprocess
import sys
from contextlib import contextmanager
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

import anyio
import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import mcp_submissions
from .lesson_sources import AUDIENCES, LENGTHS, PAPER_LIMIT
from .mcp_pdf import MAX_PDF_BYTES, PARSE_SECONDS

MAX_BASE64_CHARS = 4 * ((MAX_PDF_BYTES + 2) // 3)
ARXIV_ID = re.compile(r"(?:(?:[0-9]{4}\.[0-9]{4,5})|(?:[a-zA-Z-]+(?:\.[a-zA-Z-]+)?/[0-9]{7}))(?:v[1-9][0-9]*)?")
ARXIV_LINK = re.compile(r"https://arxiv\.org/(?:abs|pdf)/(.+?)(?:\.pdf)?")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ArxivSource(Input):
    kind: Literal["arxiv"]
    reference: str = Field(min_length=1, max_length=200)


class PdfSource(Input):
    kind: Literal["pdf"]
    filename: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=MAX_BASE64_CHARS)


class TextSource(Input):
    kind: Literal["text"]
    text: str = Field(min_length=1, max_length=PAPER_LIMIT)


class SubmitInput(Input):
    idempotency_key: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9._-]{1,128}$")]
    source: Annotated[ArxivSource | PdfSource | TextSource, Field(discriminator="kind")]
    title: str = Field(default="", max_length=200)
    audience: str = Field(default="undergrad", json_schema_extra={"enum": list(AUDIENCES)})
    length: str = Field(default="standard", json_schema_extra={"enum": list(LENGTHS)})


class StatusInput(Input):
    submission_id: UUID


def invalid(message):
    return mcp_submissions.IntakeError("invalid_input", message)


def arxiv_id(reference):
    link = ARXIV_LINK.fullmatch(reference)
    candidate = link[1] if link else reference
    if not ARXIV_ID.fullmatch(candidate):
        raise invalid("Use an arXiv ID or an https://arxiv.org abstract or PDF link.")
    return candidate


def clean(value):
    return value.replace("\0", "").strip()


async def download(arxiv):
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
            with anyio.fail_after(20):
                async with client.stream("GET", f"https://arxiv.org/pdf/{arxiv}",
                                         headers={"Accept-Encoding": "identity"}) as response:
                    if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                        raise invalid("arXiv did not deliver a PDF. Try providing the PDF directly.")
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(data) + len(chunk) > MAX_PDF_BYTES:
                            raise invalid("PDF sources must be 8 MiB or smaller.")
                        data.extend(chunk)
                    return bytes(data)
    except (httpx.HTTPError, TimeoutError):
        raise invalid("Could not download the arXiv PDF. Try again or provide the PDF directly.") from None


async def parse_pdf(data):
    if not data.startswith(b"%PDF-") or len(data) > MAX_PDF_BYTES:
        raise invalid("Provide a valid PDF of 8 MiB or smaller.")
    try:
        with anyio.fail_after(PARSE_SECONDS):
            result = await anyio.run_process(
                [sys.executable, "-m", "app.mcp_pdf"], input=data,
                stderr=subprocess.DEVNULL, check=False, env={},
            )
        if result.returncode == 0 and result.stdout:
            return result.stdout.decode("utf-8")
    except (OSError, TimeoutError, UnicodeError):
        pass
    raise invalid("The PDF is unreadable, encrypted, or exceeds the processing limits. Try source text instead.")


class Intake:
    def __init__(self):
        self.submitting = {}
        self.parsers = anyio.CapacityLimiter(2)

    @contextmanager
    def submit_slot(self, client):
        count = self.submitting.get(client, 0)
        if count >= 2:
            raise mcp_submissions.busy()
        self.submitting[client] = count + 1
        try:
            yield
        finally:
            if self.submitting[client] == 1:
                del self.submitting[client]
            else:
                self.submitting[client] -= 1

    async def prepare(self, source):
        if isinstance(source, TextSource):
            text = clean(source.text)
            if not text:
                raise invalid("Enter nonblank lesson source text.")
            return "Inline source text", text

        try:
            self.parsers.acquire_nowait()
        except anyio.WouldBlock:
            raise mcp_submissions.busy() from None
        try:
            if isinstance(source, ArxivSource):
                reference = source.reference
                return f"arXiv:{reference}", await parse_pdf(await download(reference))
            filename = clean(source.filename).replace("\\", "/").rsplit("/", 1)[-1]
            if not filename or filename in {".", ".."} or not filename.isprintable():
                raise invalid("Provide a valid PDF display filename.")
            try:
                data = base64.b64decode(source.content_base64, validate=True)
            except ValueError:
                raise invalid("Provide PDF content as valid base64.") from None
            return filename, await parse_pdf(data)
        finally:
            self.parsers.release()

    async def submit(self, client, body):
        if body.audience not in AUDIENCES or body.length not in LENGTHS:
            raise invalid("Choose a supported audience and lesson length.")
        if isinstance(body.source, ArxivSource):
            body.source.reference = arxiv_id(body.source.reference)
        with self.submit_slot(client):
            payload = json.dumps(body.model_dump(exclude={"idempotency_key"}), sort_keys=True)
            fingerprint = sha256(payload.encode()).hexdigest()
            saved = await mcp_submissions.replay(client, body.idempotency_key, fingerprint)
            if saved is not None:
                return saved
            reference, text = await self.prepare(body.source)
            return await mcp_submissions.save(
                client, body.idempotency_key, fingerprint, clean(body.title) or reference, body.source.kind,
                reference, text, body.audience, body.length,
            )
