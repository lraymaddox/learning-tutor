import asyncio
import os
import shutil
import subprocess
from uuid import uuid4

import httpx
import pytest

from app import agents, clips, db, main, minimax, providers

ROUTE = {"provider": "minimax", "billing": "payg", "model": minimax.VIDEO_MODEL}


def test_untrusted_delivery_hosts_and_redirects_are_rejected(tmp_path, monkeypatch):
    real_client = httpx.AsyncClient
    requests = []

    def redirect(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://example.invalid/clip.mp4"})

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(redirect), **kw))
    target = tmp_path / "video" / "clip.mp4"
    for url in ("http://cdn.hailuoai.com/a", "https://cdn.hailuoai.com.example.invalid/a",
                "https://user@cdn.hailuoai.com/a"):
        with pytest.raises(clips.InvalidClip, match="unsupported"):
            asyncio.run(clips._download(url, target))
    assert not requests
    with pytest.raises(clips.InvalidClip, match="redirected"):
        asyncio.run(clips._download("https://cdn.hailuoai.com/a", target))
    assert len(requests) == 1 and "authorization" not in requests[0].headers
    assert not list(target.parent.iterdir())


@pytest.mark.skipif(not os.environ.get("TEST_CLIP_DATABASE_URL"), reason="requires a disposable PostgreSQL database")
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_postgres_clip_lifecycle_survives_restart_without_duplicate_submit(tmp_path, monkeypatch):
    mp4 = tmp_path / "fixture.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=teal:s=256x256:d=1",
                    "-c:v", "libx264", str(mp4)], check=True)
    blob = mp4.read_bytes()
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_CLIP_DATABASE_URL"])
    monkeypatch.setenv("MINIMAX_API_KEY", "fixture-payg")
    monkeypatch.setattr(agents, "DATA", tmp_path)
    monkeypatch.setattr(clips, "POLL_SECONDS", 0)
    query_started, release_query = asyncio.Event(), asyncio.Event()
    submits, polls = [], []
    real_client = httpx.AsyncClient

    async def respond(request):
        if request.url.path == "/v2/video_generation":
            assert request.headers["authorization"] == "Bearer fixture-payg"
            submits.append(request)
            return httpx.Response(200, json={"task_id": str(len(submits))})
        if request.url.host == "cdn.hailuoai.com":
            assert "authorization" not in request.headers
            return httpx.Response(200, stream=httpx.ByteStream(blob))
        task_id = request.url.path.rsplit("/", 1)[-1]
        polls.append(task_id)
        if task_id == "2":
            query_started.set()
            await release_query.wait()
        return httpx.Response(200, json={"task": {"id": task_id, "status": "failed" if task_id == "1" else "succeeded",
                                                 "content": {"url": "https://cdn.hailuoai.com/clip.mp4"}}})

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))

    async def exercise():
        lesson_id, uncertain_id = uuid4(), uuid4()
        body = {"section": 0, **ROUTE}
        path = f"/api/lessons/{lesson_id}"
        section = {"title": "Coastal roots", "sentences": [{"text": "Roots slow waves."}]}

        async def capability(name):
            assert name == "video"
            return ROUTE

        monkeypatch.setattr(providers, "capability", capability)
        await db.init()
        try:
            for key in (lesson_id, uncertain_id):
                await db.q("INSERT INTO lessons(id,status,state) VALUES(%s,'ready',%s)",
                           key, db.Jsonb({"sections": [section]}))
            async with real_client(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as client:
                assert (await client.post(path + "/clip", json={**body, "retry": True})).status_code == 409
                responses = await asyncio.gather(*(client.post(path + "/clip", json=body) for _ in range(4)))
                assert sorted(result.status_code for result in responses) == [202, 409, 409, 409]
                if task := clips.jobs.get(lesson_id):
                    await task
                assert (await client.get(path + "/clip")).json()["status"] == "failed"
                assert (await db.one("SELECT status FROM lessons WHERE id=%s", lesson_id))["status"] == "ready"
                assert (await client.post(path + "/clip", json=body)).status_code == 409
                assert (await client.post(path + "/clip", json={**body, "retry": True})).status_code == 202
                await asyncio.wait_for(query_started.wait(), 5)
                assert (await clips.get(lesson_id))["task_id"] == "2"
                assert await clips.reserve(uncertain_id, 0, ROUTE, False)
                await clips.shutdown()
                await clips.resume()
                assert (await clips.get(uncertain_id))["status"] == "uncertain"
                assert not await clips.reserve(uncertain_id, 0, ROUTE, True)
                release_query.set()
                await asyncio.wait_for(clips.jobs[lesson_id], 5)
                assert len(submits) == 2 and polls == ["1", "2", "2"]
                assert (await client.post(path + "/clip", json={**body, "retry": True})).status_code == 409
                response = await client.get(path + "/clip/video", headers={"Range": "bytes=0-7"})
                assert response.status_code == 206 and response.content == blob[:8]
                assert response.headers["content-type"] == "video/mp4"
                assert (await client.delete(path)).status_code == 200
                assert await clips.get(lesson_id) is None and not clips.path_for(lesson_id).parent.exists()
                assert (await client.get(path + "/clip/video")).status_code == 404
        finally:
            await clips.shutdown()
            for key in (lesson_id, uncertain_id):
                await db.q("DELETE FROM lessons WHERE id=%s", key)
            await db.close()

    asyncio.run(exercise())
