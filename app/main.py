"""HTTP API and static player."""
import re
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from . import agents, audio_input, clips, connection_api, db, evals, mcp_submissions, media, providers
from .lesson_sources import AUDIENCES, LENGTHS, MIN_PDF_WORDS, PAPER_LIMIT, pdf_reader
from .mcp_review import router as mcp_review_router

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app):
    await db.init()
    try:
        # Resume anything that was mid-generation when the app last stopped.
        for row in await db.q("SELECT id FROM lessons WHERE status IN ('queued','running')"):
            agents.start(row["id"])
        await clips.resume()
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(mcp_submissions.maintain)
            yield
            tasks.cancel_scope.cancel()
    finally:
        await clips.shutdown()
        await db.close()


app = FastAPI(title="Paper to Lesson", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.include_router(connection_api.router)
app.include_router(mcp_review_router)


@app.middleware("http")
async def reject_cross_origin_mutations(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        local_origin = f"{request.url.scheme}://{request.headers.get('host')}"
        if (origin is not None and origin != local_origin
                or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}):
            return JSONResponse({"detail": "Open Learning Tutor locally to make changes."}, status_code=403)
    return await call_next(request)


def extract_pdf(data):
    try:
        reader = pdf_reader(data)
        page_text = [p.extract_text() or "" for p in reader.pages]
    except Exception as e:
        raise HTTPException(400, f"Could not read that PDF: {e}")
    page_text = [text.replace("\x00", "") for text in page_text]
    text = "\n\n".join(page_text)
    if len(text.split()) < MIN_PDF_WORDS:
        raise HTTPException(400, "That PDF has almost no extractable text (it may be scanned images).")
    return text, reader, page_text


async def fetch_pdf(url):
    url = url.strip()
    m = re.match(r"https?://arxiv\.org/abs/([^?#]+)", url)
    if m:
        url = f"https://arxiv.org/pdf/{m.group(1)}"
    if not re.match(r"https?://", url):
        raise HTTPException(400, "Enter a full http(s) link.")
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
            r = await c.get(url, headers={"User-Agent": "paper-to-lesson"})
    except httpx.HTTPError as e:
        raise HTTPException(400, f"Could not download that link: {e!r}")
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        raise HTTPException(400, f"That link did not return a PDF (status {r.status_code}). Download the PDF and upload it.")
    return r.content


@app.post("/api/lessons")
async def create_lesson(file: UploadFile | None = File(None), url: str = Form(""), audience: str = Form("undergrad"),
                        length: str = Form("standard"), board_style: str = Form("chalk"), review: bool = Form(True),
                        generate_images: bool = Form(False), transcript: str | None = Form(None),
                        illustration_provider: str = Form("openai"), illustration_billing: str = Form("")):
    if audience not in AUDIENCES or length not in LENGTHS:
        raise HTTPException(400, "Unknown audience or length.")
    has_file = file is not None and bool(file.filename)
    if sum((has_file, bool(url.strip()), transcript is not None)) != 1:
        raise HTTPException(400, "Choose exactly one source: PDF file, PDF link or reviewed transcript.")
    source_kind = "transcript" if transcript is not None else "pdf"
    if transcript is not None:
        transcript = transcript.replace("\0", "").strip()
        if not transcript or len(transcript) > PAPER_LIMIT:
            raise HTTPException(400, f"Enter a nonblank transcript of at most {PAPER_LIMIT:,} characters.")
    try:
        routing = await providers.snapshot(generate_images)
    except providers.ProviderError as e:
        raise HTTPException(400, str(e))
    if generate_images:
        illustration = routing["illustration"]
        if (illustration["provider"], illustration.get("billing", "")) != (illustration_provider, illustration_billing):
            raise HTTPException(409, "Illustration settings changed. Review the provider and billing before submitting.")
    lesson_id = uuid.uuid4()
    opts = {"audience": audience, "length": length, "board": board_style, "review": review,
            "generate_images": generate_images, "source_kind": source_kind}
    if transcript is None:
        data = await file.read() if has_file else await fetch_pdf(url)
        text, reader, page_text = await run_in_threadpool(extract_pdf, data)
        folder = agents.DATA / "images" / str(lesson_id)
        assets = await run_in_threadpool(media.extract_source_images, reader, page_text, folder)
        title = file.filename if has_file else url
    else:
        text, assets, title = transcript, [], "Audio transcript"
    await db.q("INSERT INTO lessons(id,title,options,paper_text,state) VALUES(%s,%s,%s,%s,%s)", lesson_id,
               title[:200], db.Jsonb(opts), text,
               db.Jsonb({"source_images": assets, "routing": routing}))
    agents.start(lesson_id)
    return {"id": str(lesson_id)}


@app.get("/api/lessons")
async def list_lessons():
    return await db.q("SELECT id,title,status,step,error,created_at FROM lessons ORDER BY created_at DESC")


async def _lesson(lesson_id):
    try:
        uuid.UUID(lesson_id)
    except ValueError:
        raise HTTPException(404, "No such lesson.")
    row = await db.one("SELECT * FROM lessons WHERE id=%s", lesson_id)
    if not row:
        raise HTTPException(404, "No such lesson.")
    return row


@app.get("/api/lessons/{lesson_id}")
async def get_lesson(lesson_id: str):
    row = await _lesson(lesson_id)
    st = row["state"]
    out = {k: row[k] for k in ("id", "title", "status", "step", "error", "options", "created_at")}
    out.update(plan=st.get("plan"), digest=st.get("digest"), flags=st.get("flags", []), quiz=st.get("quiz", []))
    if row["status"] == "ready":
        out["sections"] = [{"title": s["title"], "sentences": [{k: sn[k] for k in ("text", "cue")} for sn in s["sentences"]],
                            "cues": s["cues"], "images": s.get("images", []),
                            "audio": {k: s["audio"][k] for k in ("file", "duration", "words", "estimated")}}
                           for s in st["sections"]]
    return out


class PlanIn(BaseModel):
    objectives: list[str]
    sections: list[dict]


@app.post("/api/lessons/{lesson_id}/approve")
async def approve_plan(lesson_id: str, plan: PlanIn):
    row = await _lesson(lesson_id)
    if row["status"] != "awaiting_review":
        raise HTTPException(409, "This lesson is not waiting for a plan review.")
    new = plan.model_dump()
    problems = agents.LessonPlanner.plan_problems(new, row["options"])
    if problems:
        raise HTTPException(400, "; ".join(problems))
    state = row["state"]
    state["plan"], state["plan_approved"] = new, True
    await db.save_lesson(lesson_id, state=state, status="queued")
    agents.start(row["id"])
    return {"ok": True}


@app.post("/api/lessons/{lesson_id}/retry")
async def retry(lesson_id: str, use_current_models: bool = False):
    row = await _lesson(lesson_id)
    if row["status"] != "failed":
        raise HTTPException(409, "Only a failed lesson can be retried.")
    updates = {}
    if use_current_models:
        try:
            row["state"]["routing"] = await providers.snapshot(row["options"].get("generate_images", False))
        except providers.ProviderError as exc:
            raise HTTPException(400, str(exc)) from None
        updates["state"] = row["state"]
    await db.save_lesson(lesson_id, status="queued", error=None, **updates)
    agents.start(row["id"])
    return {"ok": True}


@app.delete("/api/lessons/{lesson_id}")
async def delete_lesson(lesson_id: str):
    row = await _lesson(lesson_id)
    await agents.stop(row["id"])
    await mcp_submissions.delete_lesson(row["id"])
    await clips.stop(row["id"])
    for kind in ("audio", "images", "video"):
        folder = agents.DATA / kind / str(row["id"])
        if folder.is_dir():
            await run_in_threadpool(shutil.rmtree, folder)
    return {"ok": True}


class ClipIn(BaseModel):
    section: int
    provider: str
    model: str
    billing: str
    retry: bool = False


@app.post("/api/lessons/{lesson_id}/clip", status_code=202)
async def create_clip(lesson_id: str, body: ClipIn):
    row = await _lesson(lesson_id)
    if row["status"] != "ready":
        raise HTTPException(409, "Finish generating the lesson before requesting a clip.")
    sections = row["state"]["sections"]
    if not 0 <= body.section < len(sections):
        raise HTTPException(400, "Choose an existing lesson section.")
    try:
        cfg = await providers.capability("video")
        if cfg != body.model_dump(include={"provider", "model", "billing"}):
            raise HTTPException(409, "Video settings changed. Review the provider, model and billing before submitting.")
        await providers.route_key(cfg)
    except providers.ProviderError as exc:
        raise HTTPException(400, str(exc)) from None
    if not await clips.reserve(row["id"], body.section, cfg, body.retry):
        raise HTTPException(409, "This lesson already has a clip request, or the request cannot be retried.")
    clips.start(row["id"], sections[body.section])
    return {"status": "submitting"}


@app.get("/api/lessons/{lesson_id}/clip")
async def get_clip(lesson_id: str):
    row = await _lesson(lesson_id)
    clip = await clips.get(row["id"])
    if not clip:
        return {"status": "not_requested"}
    return {k: clip[k] for k in ("section", "routing", "status", "error")}


@app.get("/api/lessons/{lesson_id}/clip/video")
async def clip_video(lesson_id: str):
    row = await _lesson(lesson_id)
    clip = await clips.get(row["id"])
    path = clips.path_for(row["id"])
    if not clip or clip["status"] != "ready" or not path.is_file():
        raise HTTPException(404, "No completed video clip.")
    return FileResponse(path, media_type="video/mp4", headers={"X-Content-Type-Options": "nosniff"})


@app.get("/api/lessons/{lesson_id}/audio/{name}")
async def audio(lesson_id: str, name: str):
    row = await _lesson(lesson_id)
    if not re.fullmatch(r"\d+\.(mp3|wav)", name):
        raise HTTPException(404)
    path = agents.DATA / "audio" / str(row["id"]) / name
    if not path.is_file():
        raise HTTPException(404, "Audio file is missing.")
    return FileResponse(path, media_type="audio/wav" if name.endswith("wav") else "audio/mpeg")


@app.get("/api/lessons/{lesson_id}/images/{name}")
async def lesson_image(lesson_id: str, name: str):
    row = await _lesson(lesson_id)
    if row["status"] != "ready" or not media.IMAGE_FILE.fullmatch(name):
        raise HTTPException(404)
    path = agents.DATA / "images" / str(row["id"]) / name
    if not path.is_file():
        raise HTTPException(404)
    mime = "image/png" if name.endswith(".png") else "image/jpeg"
    return FileResponse(path, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})


@app.get("/api/lessons/{lesson_id}/report")
async def report(lesson_id: str):
    row = await _lesson(lesson_id)
    checks = await db.q("SELECT gate,name,passed,score,section,evidence FROM eval_checks WHERE lesson_id=%s ORDER BY id", row["id"])
    gates = [{"id": g, "title": "Faithful to the transcript" if g == "faithful" and
              row["options"].get("source_kind") == "transcript" else t,
              "passed": all(c["passed"] for c in checks if c["gate"] == g),
              "checks": [c for c in checks if c["gate"] == g]} for g, t in evals.GATES.items()]
    per = {}
    for u in row["usage"]:
        p = per.setdefault((u["component"], u["provider"], u["model"]),
                           {"component": providers.COMPONENTS[u["component"]], "provider": u["provider"],
                            "model": u["model"], "calls": 0, "seconds": 0.0, "cost_usd": None})
        p["calls"] += 1
        for k in ("in_tokens", "out_tokens", "chars", "seconds"):
            if k in u:
                p[k] = p.get(k, 0) + u[k]
        if u.get("cost_usd") is not None:
            p["cost_usd"] = (p["cost_usd"] or 0) + u["cost_usd"]
    return {"gates": gates, "usage": list(per.values()), "redos": row["state"].get("redos", {})}


class AskIn(BaseModel):
    question: str
    draw: bool = True


@app.post("/api/lessons/{lesson_id}/ask")
async def ask(lesson_id: str, body: AskIn):
    row = await _lesson(lesson_id)
    if not body.question.strip():
        raise HTTPException(400, "Type a question first.")
    try:
        tutor = evals.Tutor(row["id"], row["options"].get("source_kind", "pdf"))
        return await tutor.answer(row["paper_text"], body.question.strip(), body.draw)
    except providers.ProviderError as e:
        raise HTTPException(502, str(e))


@app.get("/api/settings")
async def get_settings():
    import os
    saved = await db.get_setting("keys", {})
    return {
        "components": {"illustration": providers.DEFAULT_ILLUSTRATION, **await db.get_setting("components", {})},
        "labels": {**providers.COMPONENTS, **providers.CAPABILITIES},
        "text_providers": providers.TEXT_PROVIDERS, "voice_providers": providers.VOICE_PROVIDERS,
        "capability_models": providers.CAPABILITY_MODELS, "billing_labels": providers.BILLING_LABELS,
        "keys": {p: ("env" if os.environ.get(e) else "saved" if saved.get(p) else "") for p, e in providers.ENV.items()},
    }


class SettingsIn(BaseModel):
    components: dict[str, dict[str, str]]
    keys: dict[str, str] = {}


@app.put("/api/settings")
async def put_settings(body: SettingsIn):
    try:
        components = {name: providers.settings_route(name, cfg) for name, cfg in body.components.items()}
    except providers.ProviderError as exc:
        raise HTTPException(400, str(exc)) from None
    await db.set_setting("components", components)
    keys = await db.get_setting("keys", {})
    for p, k in body.keys.items():
        if p in providers.ENV and k.strip():
            keys[p] = k.strip()
    await db.set_setting("keys", keys)
    return {"ok": True}


@app.delete("/api/settings/keys/{provider}")
async def delete_key(provider: str):
    keys = await db.get_setting("keys", {})
    keys.pop(provider, None)
    await db.set_setting("keys", keys)
    return {"ok": True}


@app.get("/api/models/{provider}")
async def models(provider: str, kind: str = "text", billing: str | None = None):
    allowed = {"text": providers.TEXT_PROVIDERS, "voice": providers.VOICE_PROVIDERS, **providers.CAPABILITY_MODELS}
    if provider not in allowed.get(kind, ()):
        raise HTTPException(404)
    try:
        if provider == "minimax":
            return await providers.list_models(provider, kind, billing)
        return await providers.list_models(provider, kind)
    except providers.ProviderError as e:
        raise HTTPException(400, str(e))
    except Exception:
        raise HTTPException(502, f"Could not list models for {provider}.") from None


@app.post("/api/transcribe")
async def transcribe(request: Request):
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(415, "Upload an audio file as multipart form data.")
    max_body = audio_input.MAX_UPLOAD + 16 * 1024

    async def limited_stream():
        size = 0
        try:
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_body:
                    raise MultiPartException("Audio must be 25 MiB or smaller.")
                yield chunk
        except ClientDisconnect:
            raise MultiPartException("Audio upload was interrupted.") from None

    try:
        form = await MultiPartParser(request.headers, limited_stream(), max_files=1, max_fields=3,
                                     max_part_size=4096).parse()
    except MultiPartException as exc:
        raise HTTPException(400, exc.message) from None
    try:
        mode = form.get("mode")
        file = form.get("file")
        if not isinstance(mode, str) or mode not in audio_input.DURATION_LIMITS or not hasattr(file, "read"):
            raise HTTPException(400, "Choose an audio file or record a question first.")
        cfg = await providers.capability("transcription")
        if any(form.get(field, "") != cfg.get(field, "") for field in ("provider", "billing")):
            raise HTTPException(409, "Transcription settings changed. Reopen this page to review the provider and billing.")
        data = await file.read(audio_input.MAX_UPLOAD + 1)
    except providers.ProviderError as exc:
        raise HTTPException(400, str(exc)) from None
    finally:
        await form.close()

    async def cancel_on_disconnect(scope):
        while (await request.receive())["type"] != "http.disconnect":
            pass
        scope.cancel()

    text, failure = None, None
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(cancel_on_disconnect, tasks.cancel_scope)
        try:
            wav = await audio_input.normalize(data, mode)
            text = await providers.transcribe(cfg, wav)
        except audio_input.InvalidAudio as exc:
            failure = HTTPException(400, str(exc))
        except providers.ProviderError as exc:
            failure = HTTPException(502, str(exc))
        finally:
            tasks.cancel_scope.cancel()
    if failure is not None:
        raise failure
    if text is None:
        return JSONResponse({"detail": "Audio upload was interrupted."}, status_code=499)
    return {"text": text}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
