import asyncio
import base64
import io
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from app import agents, db, main, mcp_submissions, media, providers

SAMPLE = main.STATIC / "sample"


def test_extract_source_images_from_pdf_and_skip_duplicate_pages(tmp_path):
    writer = PdfWriter()
    writer.append(SAMPLE / "source.pdf")
    writer.append(SAMPLE / "source.pdf")
    data = io.BytesIO()
    writer.write(data)
    text, reader, pages = main.extract_pdf(data.getvalue())
    assets = media.extract_source_images(reader, pages, tmp_path)
    assert len(assets) == 1
    asset, = assets
    assert asset["page"] == 1 and asset["context"] in " ".join(text.split())
    assert media.IMAGE_FILE.fullmatch(asset["file"])
    with Image.open(tmp_path / asset["file"]) as image:
        assert image.size == (640, 420) and image.format in ("PNG", "JPEG")


def test_image_normalization_rejects_assets_below_size_floor():
    encoded = io.BytesIO()
    Image.new("RGB", (159, 200)).save(encoded, "PNG")
    assert media.normalize_image(encoded.getvalue()) is None


def test_select_images_ignores_unknown_source_references_and_uses_cue_time():
    section = {
        "cues": [{"t": 1, "sentence": 0}, {"t": 5, "sentence": 2}, {"t": 8, "sentence": 3}],
        "sentences": [
            {"image": {"source": "not-in-pdf"}},
            {"image": {"source": "figure-1"}},
            {"image": {"source": "figure-1"}},
            {"image": {"concept": "A model of a rain garden", "alt": "  Rain garden model "}},
        ],
    }
    assets = {"figure-1": {"file": "figure.png", "page": 2}}
    source, generated = media.select_images(section, assets, True)
    assert (source["t"], source["file"], source["page"]) == (5, "figure.png", 2)
    assert source["alt"]
    assert generated == {"t": 8, "concept": "A model of a rain garden", "alt": "Rain garden model"}
    assert media.select_images(section, assets, False) == (source, None)


def test_ready_lesson_without_image_metadata_still_loads(monkeypatch):
    lesson_id = str(uuid4())
    row = {
        "id": lesson_id, "title": "Saved lesson", "status": "ready", "step": "Ready", "error": None,
        "options": {"board": "chalk"}, "created_at": None,
        "state": {"sections": [{"title": "Part one", "sentences": [{"text": "Welcome", "cue": None}],
                                "cues": [], "audio": {"file": "0.wav", "duration": 1, "words": [], "estimated": False}}]},
    }

    async def one(sql, key):
        return row if key == lesson_id else None

    monkeypatch.setattr(db, "one", one)
    result = TestClient(main.app, base_url="http://127.0.0.1:8080").get(f"/api/lessons/{lesson_id}")
    assert result.status_code == 200
    section, = result.json()["sections"]
    assert section["audio"]["file"] == "0.wav" and section["images"] == []


def test_asset_is_served_only_under_its_lesson_and_removed_on_deletion(monkeypatch, tmp_path):
    lesson_id, other_id = str(uuid4()), str(uuid4())
    rows = {key: {"id": key, "status": "ready"} for key in (lesson_id, other_id)}
    folder = tmp_path / "images" / lesson_id
    image = (SAMPLE / "rain-garden.png").read_bytes()
    name = media.store_image(folder, (image, "png"))

    async def one(sql, key):
        return rows.get(key)

    async def delete(key):
        rows.pop(key)

    monkeypatch.setattr(agents, "DATA", tmp_path)
    monkeypatch.setattr(db, "one", one)
    monkeypatch.setattr(mcp_submissions, "delete_lesson", delete)
    client = TestClient(main.app, base_url="http://127.0.0.1:8080")
    url = f"/api/lessons/{lesson_id}/images/{name}"
    response = client.get(url)
    assert response.content == image and response.headers["content-type"] == "image/png"
    assert client.get(f"/api/lessons/{other_id}/images/{name}").status_code == 404
    assert client.delete(f"/api/lessons/{lesson_id}").status_code == 200
    assert not folder.exists() and client.get(url).status_code == 404


def test_image_provider_decodes_success_and_does_not_retry_uncertain_failures(monkeypatch):
    image = (SAMPLE / "rain-garden.png").read_bytes()
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) > 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(image).decode()}]})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(providers.httpx, "AsyncClient",
                        lambda **options: client_type(transport=httpx.MockTransport(respond), **options))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async def get_setting(_, default):
        return default

    monkeypatch.setattr(db, "get_setting", get_setting)

    async def exercise():
        assert await providers.generate_illustration("A sponge") == image
        with pytest.raises(providers.ProviderError):
            await providers.generate_illustration("A sponge")

    asyncio.run(exercise())
    assert len(requests) == 2
    assert requests[0].url == "https://api.openai.com/v1/images/generations"
    assert json.loads(requests[0].content)["model"] == "gpt-image-1"


def test_lesson_keeps_playable_narration_and_board_after_illustration_failure(monkeypatch, tmp_path):
    lesson_id = uuid4()
    requests = []
    row = {
        "id": lesson_id, "status": "queued",
        "options": {"length": "short", "audience": "beginner", "generate_images": True, "source_kind": "transcript"},
        "paper_text": "Mangrove roots trap sediment and slow the motion of incoming waves.",
        "state": {"source_images": [], "routing": {name: {"provider": "demo"} for name in providers.COMPONENTS}},
    }

    async def read(*_):
        return row

    async def save(_, **changes):
        row.update(changes)

    async def write(*_):
        pass

    async def fail(concept):
        requests.append(concept)
        raise providers.ProviderError("Illustration service is unavailable.")

    monkeypatch.setattr(agents, "DATA", tmp_path)
    monkeypatch.setattr(db, "one", read)
    monkeypatch.setattr(db, "save_lesson", save)
    monkeypatch.setattr(db, "q", write)
    monkeypatch.setattr(agents.evals, "write_report", write)
    monkeypatch.setattr(providers, "generate_illustration", fail)
    asyncio.run(agents.Orchestrator(lesson_id).run())
    assert row["status"] == "ready", row.get("error")
    assert len(requests) == 3
    assert any("Illustration service is unavailable" in flag["text"] for flag in row["state"]["flags"])
    for section in row["state"]["sections"]:
        assert section["cues"] and section["audio"]["duration"] > 0 and section["images"] == []
        assert (tmp_path / "audio" / str(lesson_id) / section["audio"]["file"]).is_file()
