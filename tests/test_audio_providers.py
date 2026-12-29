import asyncio
import base64
import io
import json
import shutil
import subprocess
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from app import audio_input, db, main, minimax, providers


@pytest.fixture
def local():
    return TestClient(main.app, base_url="http://127.0.0.1:8080")


@pytest.fixture
def settings(monkeypatch):
    values = {"components": {name: {"provider": "demo"} for name in providers.COMPONENTS}, "keys": {}}

    async def get(name, default):
        return values.get(name, default)

    async def set_value(name, value):
        values[name] = value

    monkeypatch.setattr(db, "get_setting", get)
    monkeypatch.setattr(db, "set_setting", set_value)
    return values


@pytest.fixture
def vendor(monkeypatch):
    def install(handler):
        client = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    return install


def wav(seconds=1, sample=b"\xff\x10"):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(sample * (16000 * seconds))
    return buf.getvalue()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
@pytest.mark.parametrize(("provider", "path", "model", "auth"), [
    ("elevenlabs", "/v1/speech-to-text", b"scribe_v3", "xi-api-key"),
    ("minimax", "/v1/speech_to_text", b"asr-1.0", "authorization"),
])
def test_transcribe_forwards_normalized_audio_to_selected_vendor(local, settings, vendor, provider, path, model, auth):
    cfg = {"provider": provider, "model": model.decode()}
    cred = provider
    fields = {"provider": provider, "mode": "upload"}
    if provider == "minimax":
        cfg["billing"] = fields["billing"] = "m_plan"
        cred = "minimax-m-plan"
    settings["components"]["transcription"] = cfg
    settings["keys"][cred] = "fixture"
    calls = []

    def respond(request):
        calls.append(request)
        assert request.url.path == path
        assert request.headers[auth] == ("fixture" if provider == "elevenlabs" else "Bearer fixture")
        assert model in request.content and b'filename="speech.wav"' in request.content
        assert b"original.wav" not in request.content
        assert b"RIFF" in request.content
        return httpx.Response(200, json={"text": " Example transcript. "})

    vendor(respond)
    response = local.post("/api/transcribe", data=fields, files={"file": ("original.wav", wav())})
    assert response.status_code == 200 and response.json() == {"text": "Example transcript."}
    assert len(calls) == 1


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_transcribe_rejects_silent_long_invalid_and_oversize_inputs(local, settings, vendor, monkeypatch):
    settings["components"]["transcription"] = {"provider": "elevenlabs", "model": "scribe_v3"}
    vendor(lambda _: pytest.fail("Invalid audio must not reach a vendor"))
    fields = {"provider": "elevenlabs", "mode": "recording"}
    for data, expected in [(wav(sample=b"\0\0"), "audible speech"), (wav(61), "60 seconds"),
                           (b"not audio", "supported audio file")]:
        response = local.post("/api/transcribe", data=fields, files={"file": ("audio.wav", data)})
        assert response.status_code == 400 and expected in response.json()["detail"]
    monkeypatch.setattr(audio_input, "MAX_UPLOAD", 128)
    response = local.post("/api/transcribe", data=fields, files={"file": ("audio.wav", wav())})
    assert response.status_code == 400 and "25 MiB" in response.json()["detail"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_seekable_m4a_temp_data_is_removed(tmp_path, monkeypatch):
    file = tmp_path / "sample.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=320:duration=1", str(file)],
                   check=True, capture_output=True)
    monkeypatch.setattr(audio_input.tempfile, "tempdir", str(tmp_path))
    normalized = asyncio.run(audio_input.normalize(file.read_bytes(), "upload"))
    with wave.open(io.BytesIO(normalized), "rb") as result:
        assert result.getnchannels() == 1 and result.getframerate() == 16000
        assert 15000 <= result.getnframes() <= 17000
    assert list(tmp_path.iterdir()) == [file]


def test_billing_stays_with_the_saved_route_and_never_falls_back(settings, vendor, monkeypatch):
    settings["components"]["reader"] = {"provider": "minimax", "model": "MiniMax-M4", "billing": "m_plan"}
    settings["components"]["voice"] = {"provider": "minimax", "model": "fixture_voice", "billing": "payg"}
    settings["keys"].update({"minimax": "saved-payg", "minimax-m-plan": "saved-plan"})
    monkeypatch.setenv("MINIMAX_API_KEY", "environment-payg")
    monkeypatch.delenv("MINIMAX_M_PLAN_API_KEY", raising=False)
    calls = []

    def respond(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer saved-plan"
        assert json.loads(request.content)["model"] == "MiniMax-M4"
        return httpx.Response(200, json={"base_resp": {"status_code": 1008, "status_msg": "private body"}})

    vendor(respond)
    route = asyncio.run(providers.snapshot())
    assert route["reader"]["billing"] == "m_plan" and route["voice"]["billing"] == "payg"
    assert "saved-plan" not in str(route) and "environment-payg" not in str(route)
    assert asyncio.run(providers.route_key(route["voice"])) == "environment-payg"
    settings["components"]["reader"]["billing"] = "payg"
    token = providers.lesson_routing.set(route)
    try:
        with pytest.raises(providers.ProviderError, match="quota") as error:
            asyncio.run(providers.complete("reader", "digest", "system", "content"))
        assert "private body" not in str(error.value)
    finally:
        providers.lesson_routing.reset(token)
    assert len(calls) == 1


def test_video_settings_require_explicit_payg(local, settings):
    video = {"provider": "minimax", "model": "MiniMax-H3"}
    for billing in ("", "m_plan"):
        assert local.put("/api/settings", json={"components": {"video": dict(video, billing=billing)}}).status_code == 400
    assert local.put("/api/settings", json={"components": {"video": dict(video, billing="payg")}}).status_code == 200
    assert local.get("/api/settings").json()["components"]["video"]["billing"] == "payg"


def test_only_edited_transcript_is_saved_and_tutor_uses_it(local, settings, monkeypatch):
    saved = {}

    async def write(sql, *args):
        if sql.startswith("INSERT INTO lessons"):
            lesson_id, title, opts, text, state = args
            saved.update(id=str(lesson_id), options=opts.obj, paper_text=text, state=state.obj)

    async def read(sql, lesson_id):
        return saved if lesson_id == saved["id"] else None

    async def complete(component, task, system, prompt, context):
        assert task == "tutor" and "from the transcript" in prompt
        assert "<source>\nEdited source sentence.\n</source>" in prompt
        return json.dumps({"answer": "The edited source provides it.", "quote": "Edited source sentence."}), {}

    monkeypatch.setattr(db, "q", write)
    monkeypatch.setattr(db, "one", read)
    monkeypatch.setattr(providers, "complete", complete)
    monkeypatch.setattr(main.agents, "start", lambda _: None)
    monkeypatch.setattr(main.media, "extract_source_images", lambda *_: pytest.fail("Transcript is not a PDF"))
    assert local.post("/api/lessons", data={"transcript": "   "}).status_code == 400
    assert local.post("/api/lessons", data={"transcript": "Edited source sentence.", "url": "https://example.org/"}).status_code == 400
    result = local.post("/api/lessons", data={"transcript": " Edited source sentence. "})
    assert result.status_code == 200
    assert saved["options"]["source_kind"] == "transcript" and saved["state"]["source_images"] == []
    answer = local.post(f"/api/lessons/{saved['id']}/ask", json={"question": "What is the source?"})
    assert answer.status_code == 200 and answer.json()["grounded"]


def test_minimax_text_usage_and_video_requests_use_published_contract(vendor):
    delivery = "https://cdn.hailuoai.com/clip.mp4"

    def respond(request):
        assert request.headers["authorization"] == "Bearer fixture"
        if request.url.path == "/v1/chat/completions":
            assert "response_format" not in json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 11}})
        if request.url.path == "/v2/video_generation":
            body = json.loads(request.content)
            assert body["duration"] == 6 and body["resolution"] == "768P" and not body["generate_audio"]
            assert "Section title" in body["content"][0]["text"]
            return httpx.Response(200, json={"task_id": "1234"})
        assert request.url.path == "/v2/query/video_generation/1234"
        return httpx.Response(200, json={"task": {"id": "1234", "status": "succeeded", "content": {"url": delivery}}})

    vendor(respond)
    assert asyncio.run(minimax.complete("fixture", "MiniMax-M4", "System", "Prompt")) == ("{}", {"in_tokens": 11})
    assert asyncio.run(minimax.submit_video("fixture", "Section title", "Narration")) == "1234"
    assert asyncio.run(minimax.query_video("fixture", "1234")) == ("succeeded", delivery)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
@pytest.mark.parametrize("provider", ["minimax", "elevenlabs"])
def test_narration_uses_provider_specific_voice_and_timing(provider, settings, vendor):
    settings["components"]["voice"] = {"provider": provider, "model": "fixture_voice"}
    settings["keys"][provider] = "fixture"
    if provider == "minimax":
        settings["components"]["voice"]["billing"] = "payg"
    audio = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-f", "mp3", "pipe:1"], check=True, capture_output=True,
    ).stdout
    text = "One example."

    def respond(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/get_voice":
            assert body == {"voice_type": "system"}
            return httpx.Response(200, json={"system_voice": [{"voice_id": "fixture_voice", "voice_name": "Fixture"}]})
        if provider == "minimax":
            assert request.url.path == "/v1/t2a_v2" and body["model"] == "speech-2.8-turbo"
            assert body["voice_setting"] == {"voice_id": "fixture_voice"}
            return httpx.Response(200, json={"data": {"status": 2, "audio": audio.hex()}})
        assert request.url.path == "/v1/text-to-speech/fixture_voice/with-timestamps"
        assert body["model_id"] == "eleven_multilingual_v2" and request.headers["xi-api-key"] == "fixture"
        return httpx.Response(200, json={
            "audio_base64": base64.b64encode(audio).decode(),
            "alignment": {"characters": list(text), "character_start_times_seconds": [i / 20 for i in range(len(text))],
                          "character_end_times_seconds": [(i + 1) / 20 for i in range(len(text))]},
        })

    vendor(respond)
    output, mime, duration, words, estimated, _ = asyncio.run(providers.speak([text]))
    assert output == audio and mime == "audio/mpeg" and 0.9 < duration < 1.2
    assert estimated == (provider == "minimax") and [word["w"] for word in words] == text.split()
    if provider == "elevenlabs":
        assert words[1]["s"] == 0.2


def test_minimax_illustration_uses_selected_billing_and_decodes_image(settings, vendor):
    settings["components"]["illustration"] = {"provider": "minimax", "billing": "m_plan", "model": minimax.IMAGE_MODEL}
    settings["keys"]["minimax-m-plan"] = "fixture-plan"
    raw = b"fixture image bytes"

    def respond(request):
        assert request.url.path == "/v1/images/generations"
        assert request.headers["authorization"] == "Bearer fixture-plan"
        body = json.loads(request.content)
        assert body["model"] == "MiniMax-H3-Image" and body["response_format"] == "b64_json"
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(raw).decode()}]})

    vendor(respond)
    assert asyncio.run(providers.generate_illustration("A rain garden")) == raw


def test_disconnect_cancels_audio_normalization_before_vendor_dispatch(settings, vendor, monkeypatch):
    settings["components"]["transcription"] = {"provider": "elevenlabs", "model": "scribe_v3"}
    vendor(lambda _: pytest.fail("An abandoned request must not reach a vendor"))
    request = httpx.Request("POST", "http://localhost/api/transcribe", files={"file": ("audio.wav", wav())},
                            data={"provider": "elevenlabs", "mode": "upload"})

    async def exercise():
        started = asyncio.Event()
        interrupted = asyncio.Event()
        body_sent = False

        async def normalize(*_):
            started.set()
            try:
                await asyncio.Future()
            finally:
                interrupted.set()

        async def receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": request.read(), "more_body": False}
            await started.wait()
            return {"type": "http.disconnect"}

        async def send(_):
            pass

        monkeypatch.setattr(audio_input, "normalize", normalize)
        scope = {"type": "http", "method": "POST", "scheme": "http", "path": request.url.path,
                 "query_string": b"", "headers": [(name.lower(), value) for name, value in request.headers.raw]}
        await asyncio.wait_for(main.app(scope, receive, send), 2)
        assert interrupted.is_set()

    asyncio.run(exercise())
