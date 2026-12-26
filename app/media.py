"""Lesson image limits, storage, and narration cue selection."""
import hashlib
import io
import re
from uuid import uuid4

from PIL import Image
from pypdf.errors import PyPdfError

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 12_000_000
IMAGE_FILE = re.compile(r"[a-f0-9]{32}\.(?:png|jpg)")
MAX_GENERATED = 3
PDF_IMAGE_ERRORS = (PyPdfError, Image.DecompressionBombError, OSError, ValueError,
                    TypeError, LookupError, RecursionError, SyntaxError)


def normalize_image(data):
    if len(data) > MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "JP2", "TIFF"]) as image:
            if min(image.size) < 160 or image.width * image.height > MAX_PIXELS:
                return None
            output = io.BytesIO()
            if image.format == "JPEG":
                image.convert("RGB").save(output, "JPEG", quality=88)
                extension = "jpg"
            else:
                image.convert("RGBA" if "A" in image.getbands() else "RGB").save(output, "PNG")
                extension = "png"
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError):
        return None
    return (output.getvalue(), extension) if output.tell() <= MAX_IMAGE_BYTES else None


def store_image(folder, normalized):
    data, extension = normalized
    filename = f"{uuid4().hex}.{extension}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / filename).write_bytes(data)
    return filename


def extract_source_images(reader, page_text, folder):
    assets, seen = [], set()
    for index in range(min(len(reader.pages), 30)):
        try:
            images = reader.pages[index].images
            keys = images.keys()[:32]
        except PDF_IMAGE_ERRORS:
            continue
        for key in keys:
            try:
                normalized = normalize_image(images[key].data)
            except PDF_IMAGE_ERRORS:
                continue
            if normalized is None:
                continue
            digest = hashlib.sha256(normalized[0]).digest()
            if digest in seen:
                continue
            try:
                filename = store_image(folder, normalized)
            except OSError:
                return assets
            seen.add(digest)
            assets.append({
                "id": f"figure-{len(assets) + 1}", "file": filename,
                "page": index + 1, "context": " ".join(page_text[index].split())[:300],
            })
            if len(assets) == 8:
                return assets
    return assets


def select_images(section, source_assets, allow_generated):
    source, generated = None, None
    for cue in section["cues"]:
        spec = section["sentences"][cue["sentence"]].get("image")
        if not isinstance(spec, dict):
            continue
        figure_id, concept, alt = spec.get("source"), spec.get("concept"), spec.get("alt")
        alt = " ".join(alt.split())[:200] if isinstance(alt, str) else ""
        if source is None and isinstance(figure_id, str) and figure_id in source_assets:
            asset = source_assets[figure_id]
            source = {"t": cue["t"], "file": asset["file"], "page": asset["page"],
                      "kind": "source", "alt": alt or f"Figure from page {asset['page']} of the source PDF"}
        elif allow_generated and generated is None and isinstance(concept, str):
            concept = " ".join(concept.split())[:400]
            if concept:
                generated = {"t": cue["t"], "concept": concept, "alt": alt or concept[:200]}
    return source, generated
