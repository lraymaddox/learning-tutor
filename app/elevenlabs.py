"""ElevenLabs speech recognition."""
import httpx

from .provider_errors import ProviderError


async def transcribe(key, audio):
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15)) as client:
            response = await client.post(
                "https://api.elevenlabs.io/v1/speech-to-text",
                headers={"xi-api-key": key}, data={"model_id": "scribe_v3"},
                files={"file": ("speech.wav", audio, "audio/wav")},
            )
        if response.status_code in (401, 403):
            raise ProviderError("ElevenLabs denied access. Check your key and speech-to-text permissions in Models.")
        if response.status_code in (402, 429):
            raise ProviderError("ElevenLabs usage is unavailable. Check your quota and try again.")
        response.raise_for_status()
        return response.json().get("text")
    except (httpx.HTTPError, AttributeError, ValueError):
        raise ProviderError("ElevenLabs could not transcribe this audio. Check the file and try again.") from None
