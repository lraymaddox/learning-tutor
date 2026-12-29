"""Normalize supported local audio to bounded mono WAV before sending it."""
import asyncio
import io
import sys
import tempfile
import wave
from array import array
from pathlib import Path

import anyio

MAX_UPLOAD = 25 * 1024 * 1024
DURATION_LIMITS = {"recording": 60, "upload": 480}
SAMPLE_RATE = 16000


class InvalidAudio(ValueError):
    pass


def _format(header, recording):
    if header.startswith(b"RIFF") and header[8:12] == b"WAVE":
        return "wav"
    if header.startswith(b"ID3") or len(header) >= 2 and header[0] == 255 and header[1] & 224 == 224:
        return "mp3"
    if header.startswith(b"OggS"):
        return "ogg"
    if header[4:8] == b"ftyp":
        return "mov"
    if recording and header.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    raise InvalidAudio("Choose a supported audio file: MP3, WAV, M4A or Ogg.")


async def run_ffmpeg(args, timeout, *, audio=None):
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-v", "error", *args,
        stdin=asyncio.subprocess.PIPE if audio is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(proc.communicate(audio), timeout)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            with anyio.CancelScope(shield=True):
                await proc.communicate()
    if proc.returncode:
        raise InvalidAudio("The media could not be decoded.")
    return output


async def normalize(data, mode):
    if len(data) > MAX_UPLOAD:
        raise InvalidAudio("Audio must be 25 MiB or smaller.")
    limit = DURATION_LIMITS[mode]
    fmt = _format(data[:12], mode == "recording")
    output = ["-map", "0:a:0", "-t", str(limit + 1), "-ac", "1", "-ar", str(SAMPLE_RATE),
              "-f", "s16le", "pipe:1"]
    try:
        if fmt == "mov":
            # Some M4A files place the index after their audio data, so the input must be seekable.
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "audio.m4a"
                path.write_bytes(data)
                pcm = await run_ffmpeg(["-xerror", "-protocol_whitelist", "file", "-f", "mov",
                                        "-enable_drefs", "0", "-i", str(path), *output], 35)
        else:
            pcm = await run_ffmpeg(["-xerror", "-protocol_whitelist", "pipe", "-f", fmt, "-i", "pipe:0",
                                    *output], 35, audio=data)
    except (InvalidAudio, OSError, TimeoutError):
        raise InvalidAudio("This audio could not be decoded. Export it as MP3, WAV, M4A or Ogg and try again.") from None
    if len(pcm) > 2 * SAMPLE_RATE * limit:
        raise InvalidAudio(f"Audio must be {limit} seconds or shorter.")
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples or (max(samples) <= 8 and min(samples) >= -8):
        raise InvalidAudio("No audible speech was found. Try a different recording.")
    wav = io.BytesIO()
    with wave.open(wav, "wb") as file:
        file.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        file.writeframes(pcm)
    return wav.getvalue()
