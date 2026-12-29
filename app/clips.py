"""One asynchronous, explicitly requested illustration clip per lesson."""
import asyncio
import logging
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import agents, audio_input, db, minimax, providers

MAX_BYTES = 24 * 1024 * 1024
DELIVERY_HOSTS = {"cdn.hailuoai.com"}
POLL_SECONDS = 10
UNCERTAIN = "MiniMax did not confirm a task ID. A clip may have been charged; this lesson will not submit another."
LOG = logging.getLogger(__name__)
jobs = {}


class InvalidClip(ValueError):
    pass


def path_for(lesson_id):
    return agents.DATA / "video" / str(lesson_id) / "clip.mp4"


async def reserve(lesson_id, section, routing, retry):
    return await db.one(
        """INSERT INTO lesson_clips(lesson_id,section,routing,status)
           SELECT id,%s,%s,'submitting' FROM lessons WHERE id=%s AND status='ready'
               AND (NOT %s OR EXISTS (SELECT 1 FROM lesson_clips WHERE lesson_id=%s))
           ON CONFLICT(lesson_id) DO UPDATE SET section=EXCLUDED.section, routing=EXCLUDED.routing,
               status='submitting', task_id=NULL, error=NULL
               WHERE lesson_clips.status='failed' AND %s
           RETURNING status""",
        section, db.Jsonb(routing), lesson_id, retry, lesson_id, retry,
    )


async def get(lesson_id):
    return await db.one("SELECT section,routing,status,task_id,error FROM lesson_clips WHERE lesson_id=%s", lesson_id)


async def update(lesson_id, status, *, task_id=None, error=None):
    await db.q("UPDATE lesson_clips SET status=%s,task_id=%s,error=%s WHERE lesson_id=%s",
               status, task_id, error, lesson_id)


async def _download(url, target):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in DELIVERY_HOSTS or parsed.port not in (None, 443)
                or parsed.username is not None or parsed.password is not None):
            raise ValueError
    except (AttributeError, TypeError, ValueError):
        raise InvalidClip("MiniMax returned an unsupported video delivery address.") from None
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        pending = Path(temp) / "clip.mp4"
        async with asyncio.timeout(45), httpx.AsyncClient(
                timeout=15, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if response.is_redirect:
                    raise InvalidClip("MiniMax redirected the video download.")
                response.raise_for_status()
                size = 0
                with pending.open("wb") as file:
                    async for chunk in response.aiter_raw():
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise InvalidClip("The generated clip exceeds the local download limit.")
                        file.write(chunk)
        with pending.open("rb") as file:
            if file.read(8)[4:] != b"ftyp":
                raise InvalidClip("MiniMax did not deliver an MP4 clip.")
        try:
            progress = await audio_input.run_ffmpeg(
                ["-xerror", "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
                 "-i", str(pending), "-map", "0:v:0", "-frames:v", "1", "-progress", "pipe:1",
                 "-f", "null", "-"],
                15,
            )
        except (audio_input.InvalidAudio, OSError, TimeoutError):
            raise InvalidClip("MiniMax did not deliver a playable MP4 clip.") from None
        if b"frame=1\n" not in progress:
            raise InvalidClip("MiniMax delivered an MP4 without playable video.")
        pending.replace(target)


async def _submit(lesson_id, route, section):
    try:
        key = await providers.route_key(route)
    except providers.ProviderError as exc:
        await update(lesson_id, "failed", error=str(exc))
        return None
    try:
        task_id = await minimax.submit_video(key, section["title"], " ".join(s["text"] for s in section["sentences"]))
    except minimax.RequestRejected as exc:
        await update(lesson_id, "failed", error=str(exc))
        return None
    except providers.ProviderError:
        await update(lesson_id, "uncertain", error=UNCERTAIN)
        return None
    await update(lesson_id, "processing", task_id=task_id)
    return task_id


async def _poll(lesson_id, route, task_id):
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            key = await providers.route_key(route)
            status, url = await minimax.query_video(key, task_id)
            if status in {"failed", "cancelled", "expired"}:
                await update(lesson_id, "failed", task_id=task_id, error=f"MiniMax reported that this task {status}.")
                return
            if status == "succeeded":
                await _download(url, path_for(lesson_id))
                await update(lesson_id, "ready", task_id=task_id)
                return
            await update(lesson_id, "processing", task_id=task_id)
        except InvalidClip as exc:
            await update(lesson_id, "delivery_failed", task_id=task_id, error=str(exc))
            return
        except (OSError, TimeoutError, httpx.HTTPError):
            await update(lesson_id, "processing", task_id=task_id,
                         error="Could not download the clip yet. The app will retry the download, not generate again.")
        except providers.ProviderError as exc:
            await update(lesson_id, "processing", task_id=task_id, error=str(exc))


async def _run(lesson_id, section):
    try:
        job = await get(lesson_id)
        if not job:
            return
        task_id = job["task_id"]
        if job["status"] == "submitting" and section is not None:
            task_id = await _submit(lesson_id, job["routing"], section)
        if task_id:
            await _poll(lesson_id, job["routing"], task_id)
    finally:
        if jobs.get(lesson_id) is asyncio.current_task():
            jobs.pop(lesson_id)


def start(lesson_id, section=None):
    task = asyncio.create_task(_run(lesson_id, section))
    jobs[lesson_id] = task
    task.add_done_callback(_log_failure)


def _log_failure(task):
    if not task.cancelled() and task.exception() is not None:
        LOG.error("Video worker stopped: %s. Restart the app to recover existing jobs.", type(task.exception()).__name__)


async def resume():
    # A restart cannot tell whether a submission without a saved task ID reached MiniMax.
    await db.q("UPDATE lesson_clips SET status='uncertain',error=%s WHERE status='submitting'", UNCERTAIN)
    for row in await db.q("SELECT lesson_id FROM lesson_clips WHERE status='processing' AND task_id IS NOT NULL"):
        start(row["lesson_id"])


async def stop(lesson_id):
    task = jobs.pop(lesson_id, None)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def shutdown():
    await asyncio.gather(*(stop(lesson_id) for lesson_id in list(jobs)))
