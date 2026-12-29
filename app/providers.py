"""Thin provider layer: text models and voices, one function each way.

Every component (reader, planner, narrator, board, quiz, tutor, judge, voice)
is configured independently on the Models page.
"""
import asyncio
import base64
import io
import json
import os
import subprocess
import tempfile
import time
from contextvars import ContextVar
from pathlib import Path

import anthropic
import httpx

from . import connections, db, elevenlabs, minimax, mock
from .media import MAX_IMAGE_BYTES
from .provider_errors import ProviderError

TEXT_PROVIDERS = ["anthropic", "openai", "chatgpt", "google", "openrouter", "openrouter-connected", "grok", "minimax", "demo"]
VOICE_PROVIDERS = ["elevenlabs", "openai", "google", "openrouter-connected", "minimax", "demo"]
COMPONENTS = {
    "reader": "Paper reader",
    "planner": "Lesson planner",
    "narrator": "Narration writer",
    "board": "Board artist",
    "voice": "Narrator voice",
    "quiz": "Quiz writer",
    "tutor": "Tutor",
    "judge": "Eval judge",
}
CAPABILITIES = {
    "transcription": "Transcription",
    "illustration": "Illustration",
    "video": "Video",
}
CAPABILITY_MODELS = {
    "transcription": {"elevenlabs": "scribe_v3", "minimax": minimax.ASR_MODEL},
    "illustration": {"openai": "gpt-image-1", "minimax": minimax.IMAGE_MODEL},
    "video": {"minimax": minimax.VIDEO_MODEL},
}
DEFAULT_ILLUSTRATION = {"provider": "openai", "model": CAPABILITY_MODELS["illustration"]["openai"]}
BILLING_LABELS = {"payg": "Pay as you go", "m_plan": "M Plan quota or Credits"}
ENV = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google": "GOOGLE_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "grok": "XAI_API_KEY",
    "elevenlabs": "ELEVENLABS_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "minimax-m-plan": "MINIMAX_M_PLAN_API_KEY",
}
OPENAI_VOICES = ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]
TIMEOUT = httpx.Timeout(600, connect=20)
OPENROUTER = "https://openrouter.ai/api/v1"
GROK = "https://api.grok.com/v1"
OPENROUTER_SPEECH = "elevenlabs/eleven-v3"
CONNECTED_ERRORS = {
    "chatgpt": ("ChatGPT plan", "Reconnect in Models", "check ChatGPT usage or credits"),
    "openrouter-connected": ("Connected OpenRouter", "Reconnect in Models", "check OpenRouter credits"),
    "grok": ("Grok API", "Check the Grok API key in Models", "check Grok developer billing"),
}
lesson_routing = ContextVar("lesson_routing", default=None)


def billing_options(kind):
    return ("payg",) if kind == "video" else ("payg", "m_plan")


async def key_for(provider, account=None, *, billing=None):
    if provider == "demo":
        return "demo"
    if provider in connections.PROVIDERS:
        try:
            return await connections.credential(provider, account)
        except connections.ConnectionError as exc:
            raise ProviderError(str(exc)) from None
    credential = provider
    if provider == "minimax":
        if billing not in BILLING_LABELS:
            raise ProviderError("Choose MiniMax billing on the Models page.")
        if billing == "m_plan":
            credential = "minimax-m-plan"
    k = os.environ.get(ENV[credential]) or (await db.get_setting("keys", {})).get(credential)
    if not k:
        label = f"MiniMax ({BILLING_LABELS[billing]})" if provider == "minimax" else provider
        raise ProviderError(f"No API key saved for {label}. Add one on the Models page.")
    return k


async def component(name):
    routing = lesson_routing.get()
    if routing is not None and name in routing:
        return routing[name]
    cfg = _component(await db.get_setting("components", {}), name)
    if routing is not None and (cfg["provider"] in connections.PROVIDERS or cfg["provider"] == "minimax"):
        raise ProviderError("This lesson has no saved provider route. Retry with current model settings to use this provider.")
    return cfg


def _component(settings, name):
    cfg = settings.get(name) or {}
    if not cfg.get("provider"):
        raise ProviderError(f"No provider chosen for '{COMPONENTS[name]}'. Set it on the Models page.")
    if cfg["provider"] != "demo" and not cfg.get("model"):
        raise ProviderError(f"No model chosen for '{COMPONENTS[name]}'. Set it on the Models page.")
    return cfg


def settings_route(name, cfg):
    kind = name if name in CAPABILITIES or name == "voice" else "text"
    allowed = CAPABILITY_MODELS.get(kind, VOICE_PROVIDERS if kind == "voice" else TEXT_PROVIDERS)
    provider, model = cfg.get("provider"), cfg.get("model", "").strip()
    if name not in COMPONENTS and name not in CAPABILITIES or provider not in allowed:
        raise ProviderError(f"Unknown component or provider: {name}")
    if (kind in CAPABILITIES and model != allowed[provider]
            or kind == "text" and provider == "minimax" and model not in minimax.TEXT_MODELS):
        raise ProviderError(f"Choose a supported model for {name}.")
    route = {"provider": provider, "model": model}
    if provider == "minimax":
        billing = cfg.get("billing")
        if billing not in billing_options(kind):
            raise ProviderError(f"Choose valid MiniMax billing for {name}.")
        route["billing"] = billing
    return route


async def capability(name):
    routing = lesson_routing.get()
    if routing is not None and name == "illustration":
        return routing.get(name, DEFAULT_ILLUSTRATION)
    cfg = (await db.get_setting("components", {})).get(name)
    if cfg is None and name == "illustration":
        return DEFAULT_ILLUSTRATION
    if not cfg:
        raise ProviderError(f"Choose a provider for {CAPABILITIES[name]} on the Models page.")
    return settings_route(name, cfg)


async def route_key(cfg):
    if cfg["provider"] == "minimax":
        return await key_for("minimax", billing=cfg.get("billing"))
    return await key_for(cfg["provider"], cfg.get("account"))


async def transcribe(cfg, audio):
    key = await route_key(cfg)
    adapter = minimax if cfg["provider"] == "minimax" else elevenlabs
    text = await adapter.transcribe(key, audio)
    if not isinstance(text, str) or not text.strip():
        raise ProviderError("No speech was transcribed. Try a clear recording with audible speech.")
    return text.strip()


async def snapshot(generate_images=False):
    settings = await db.get_setting("components", {})
    routing = {}
    accounts = {}
    for name in COMPONENTS:
        cfg = _component(settings, name)
        provider = cfg["provider"]
        billing = cfg.get("billing")
        identity = provider, billing
        if identity not in accounts:
            try:
                account = connections.selected_account(provider) if provider in connections.PROVIDERS else None
            except connections.ConnectionError as exc:
                raise ProviderError(str(exc)) from None
            if provider in connections.PROVIDERS and account is None:
                raise ProviderError(f"Connect {CONNECTED_ERRORS[provider][0]} on the Models page.")
            await route_key(dict(cfg, account=account))
            accounts[identity] = account
        routing[name] = {"provider": provider, "model": cfg.get("model", ""), "account": accounts[identity]}
        if provider == "minimax":
            routing[name]["billing"] = billing
    if generate_images:
        routing["illustration"] = await capability("illustration")
    return routing


def _check(r, provider):
    if r.status_code >= 400:
        raise ProviderError(f"{provider} returned {r.status_code}: {r.text[:400]}")
    return r


def _check_connected(response, provider):
    if response.is_success:
        return response
    name, reconnect, billing = CONNECTED_ERRORS[provider]
    status = response.status_code
    if status in (401, 403):
        raise ProviderError(f"{name} access was denied. {reconnect}, or check access to the selected model.")
    if status in (402, 429):
        raise ProviderError(f"{name} usage is unavailable. Please {billing} and try again.")
    if status in (400, 404, 422):
        raise ProviderError(f"{name} rejected this request. Check the selected model or voice in Models.")
    raise ProviderError(f"{name} is unavailable. Try again later.")


async def _sse_events(lines):
    data = []
    async for line in lines:
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            yield json.loads("\n".join(data))
            data.clear()


async def _chatgpt_text(key, model, system, prompt):
    body = {"model": model, "instructions": system, "input": [{"role": "user", "content": prompt}],
            "store": False, "stream": True}
    parts = []
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            async with client.stream("POST", f"{connections.OPENAI_RESOURCE}/responses",
                                     headers={"Authorization": f"Bearer {key}"}, json=body) as response:
                _check_connected(response, "chatgpt")
                async for event in _sse_events(response.aiter_lines()):
                    event_type = event["type"]
                    if event_type == "response.output_text.delta":
                        parts.append(event["delta"])
                    elif event_type in {"response.failed", "response.incomplete", "error",
                                        "response.refusal.delta", "response.refusal.done"}:
                        raise ProviderError("ChatGPT plan did not complete this request. Check usage or try another available model.")
                    elif event_type == "response.completed":
                        text = "".join(parts)
                        if not text.strip():
                            raise ProviderError("ChatGPT plan completed without usable text. Try another available model.")
                        usage = event["response"].get("usage") or {}
                        return text, usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise ProviderError("ChatGPT plan returned an interrupted or invalid response. Try again.") from None
    raise ProviderError("ChatGPT plan ended before completing the response. Try again.")


async def _post(provider, url, headers, body, tries=3):
    if provider in CONNECTED_ERRORS:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                return _check_connected(await client.post(url, headers=headers, json=body), provider)
        except httpx.HTTPError:
            raise ProviderError(f"{CONNECTED_ERRORS[provider][0]} could not be reached. Try again.") from None
    last = None
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        for attempt in range(tries):
            try:
                r = await c.post(url, headers=headers, json=body)
            except httpx.HTTPError as e:
                last = ProviderError(f"{provider} network error: {e!r}")
            else:
                if r.status_code not in (408, 409, 429) and r.status_code < 500:
                    return _check(r, provider)
                last = ProviderError(f"{provider} returned {r.status_code}: {r.text[:400]}")
            await asyncio.sleep(2 ** attempt * 2)
    raise last


async def generate_illustration(concept):
    cfg = await capability("illustration")
    key = await route_key(cfg)
    prompt = ("Draw a simple conceptual illustration for a lesson. Do not include text, numbers, "
              "labels or reproductions of published figures. Concept: " + concept)
    if cfg["provider"] == "minimax":
        return await minimax.illustration(key, prompt)
    payload = {
        "model": "gpt-image-1", "size": "1024x1024", "quality": "low", "output_format": "jpeg",
        "prompt": prompt,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=20)) as client:
            response = await client.post("https://api.openai.com/v1/images/generations",
                                         headers={"Authorization": f"Bearer {key}"}, json=payload)
        response.raise_for_status()
        encoded = response.json()["data"][0]["b64_json"]
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
            raise ValueError("Invalid image size")
        return base64.b64decode(encoded, validate=True)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ProviderError("OpenAI could not generate an illustration.") from exc


async def complete(comp, task, system, prompt, ctx=None):
    """Run one text-model call for a component. Returns (text, usage)."""
    cfg = await component(comp)
    provider, model = cfg["provider"], cfg.get("model", "")
    key = await route_key(cfg)
    t0 = time.monotonic()
    usage = {"component": comp, "task": task, "provider": provider, "model": model}
    if provider == "minimax":
        text, counts = await minimax.complete(key, model, system, prompt)
        return text, dict(usage, **counts, seconds=round(time.monotonic() - t0, 2))
    if provider == "demo":
        text, tin, tout = mock.text(task, ctx or {}), 0, 0
    elif provider == "anthropic":
        client = anthropic.AsyncAnthropic(api_key=key, max_retries=3)
        try:
            async with client.messages.stream(
                model=model, max_tokens=32000, system=system,
                messages=[{"role": "user", "content": prompt}],
            ) as stream:
                msg = await stream.get_final_message()
        except anthropic.APIError as e:
            raise ProviderError(f"anthropic: {e}") from e
        if msg.stop_reason == "refusal":
            raise ProviderError("anthropic declined this request (stop_reason: refusal).")
        if msg.stop_reason == "max_tokens":
            raise ProviderError("anthropic stopped at the output limit before finishing.")
        text = "".join(b.text for b in msg.content if b.type == "text")
        tin, tout = msg.usage.input_tokens, msg.usage.output_tokens
    elif provider == "chatgpt":
        text, tin, tout = await _chatgpt_text(key, model, system, prompt)
    elif provider in ("openai", "openrouter", "openrouter-connected", "grok"):
        url = {"openai": connections.OPENAI_RESOURCE, "grok": GROK}.get(provider, OPENROUTER) + "/chat/completions"
        body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        if provider in ("openrouter", "openrouter-connected"):
            body["usage"] = {"include": True}
        response = await _post(provider, url, {"Authorization": f"Bearer {key}"}, body)
        try:
            j = response.json()
            choice = j["choices"][0]
            text = choice["message"].get("content") or ""
            if provider in CONNECTED_ERRORS and (choice.get("finish_reason") != "stop" or not text.strip()):
                raise ValueError("No completed text")
            u = j.get("usage") or {}
            tin, tout = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise ProviderError(f"{provider} did not return a complete text response. Check the selected model.") from None
        if u.get("cost") is not None:
            usage["cost_usd"] = u["cost"]
    elif provider == "google":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model.removeprefix('models/')}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        j = (await _post(provider, url, {"x-goog-api-key": key}, body)).json()
        cands = j.get("candidates") or []
        if not cands or "content" not in cands[0]:
            raise ProviderError(f"google returned no content: {str(j)[:300]}")
        text = "".join(p.get("text", "") for p in cands[0]["content"].get("parts", []))
        u = j.get("usageMetadata") or {}
        tin, tout = u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)
    else:
        raise ProviderError(f"Unknown text provider '{provider}'")
    usage.update(in_tokens=tin, out_tokens=tout, seconds=round(time.monotonic() - t0, 2))
    return text, usage


# ---------------------------------------------------------------- voices

def _words_from_chars(chars, starts, ends):
    words, cur, s, e = [], "", None, None
    for ch, a, b in zip(chars, starts, ends):
        if ch.isspace():
            if cur:
                words.append({"w": cur, "s": s, "e": e})
            cur, s = "", None
        else:
            if s is None:
                s = a
            cur, e = cur + ch, b
    if cur:
        words.append({"w": cur, "s": s, "e": e})
    return words


def estimate_words(text, duration):
    """Spread a known duration over words by length. Used when a voice returns no timings."""
    ws = text.split()
    total = sum(len(w) + 1 for w in ws) or 1
    out, t = [], 0.0
    for w in ws:
        d = duration * (len(w) + 1) / total
        out.append({"w": w, "s": round(t, 3), "e": round(t + d, 3)})
        t += d
    return out


def _mp3_seconds(data):
    from mutagen.mp3 import MP3
    return MP3(io.BytesIO(data)).info.length


def _join_mp3(parts):
    # Each chunk has its own duration header; remux so the player can seek through all chunks.
    try:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            names = [f"chunk-{i}.mp3" for i in range(len(parts))]
            for name, audio in zip(names, parts):
                (folder / name).write_bytes(audio)
            (folder / "inputs.txt").write_text("".join(f"file {name}\n" for name in names))
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-f", "concat", "-safe", "1",
                 "-protocol_whitelist", "file", "-i", "inputs.txt",
                 "-map", "0:a:0", "-c:a", "copy", "joined.mp3"],
                cwd=folder, check=True, timeout=30, stderr=subprocess.DEVNULL,
            )
            return (folder / "joined.mp3").read_bytes()
    except (OSError, subprocess.SubprocessError):
        raise ProviderError("Could not join narration. Check that FFmpeg is installed and retry.") from None


def _chunks(sentences, limit):
    out, cur = [], ""
    for s in sentences:
        s = s.strip()
        if cur and len(cur) + len(s) + 1 > limit:
            out.append(cur)
            cur = ""
        while len(s) > limit:
            split = s.rfind(" ", 0, limit + 1)
            if split <= 0:
                split = limit
            out.append(s[:split])
            s = s[split:].lstrip()
        cur = (cur + " " + s).strip()
    if cur:
        out.append(cur)
    return out


async def _speak_chunk(provider, voice, key, text):
    """Returns (audio bytes, mime, duration, words or None)."""
    if provider == "demo":
        return mock.speech(text)
    if provider == "minimax":
        from mutagen import MutagenError
        audio = await minimax.speech(key, voice, text)
        try:
            return audio, "audio/mpeg", _mp3_seconds(audio), None
        except MutagenError:
            raise ProviderError("MiniMax did not return playable MP3 narration.") from None
    if provider == "openrouter-connected":
        from mutagen import MutagenError
        r = await _post(provider, f"{OPENROUTER}/audio/speech", {"Authorization": f"Bearer {key}"},
                        {"model": OPENROUTER_SPEECH, "voice": voice, "input": text, "response_format": "mp3"})
        try:
            return r.content, "audio/mpeg", _mp3_seconds(r.content), None
        except MutagenError:
            raise ProviderError("OpenRouter did not return playable MP3 narration.") from None
    if provider == "elevenlabs":
        j = (await _post(provider, f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/with-timestamps",
                         {"xi-api-key": key}, {"text": text, "model_id": "eleven_multilingual_v2"})).json()
        audio = base64.b64decode(j["audio_base64"])
        al = j.get("alignment")
        words = _words_from_chars(al["characters"], al["character_start_times_seconds"],
                                  al["character_end_times_seconds"]) if al else None
        if words is not None and len(words) != len(text.split()):
            words = None
        return audio, "audio/mpeg", _mp3_seconds(audio), words
    if provider == "openai":
        r = await _post(provider, "https://api.openai.com/v1/audio/speech", {"Authorization": f"Bearer {key}"},
                        {"model": "tts-1", "voice": voice, "input": text, "response_format": "mp3"})
        return r.content, "audio/mpeg", _mp3_seconds(r.content), None
    if provider == "google":
        from html import escape
        ws = text.split()
        ssml = "<speak>" + " ".join(f'<mark name="{i}"/>{escape(w)}' for i, w in enumerate(ws)) + "</speak>"
        j = (await _post(provider, "https://texttospeech.googleapis.com/v1beta1/text:synthesize", {"x-goog-api-key": key}, {
            "input": {"ssml": ssml}, "voice": {"languageCode": "-".join(voice.split("-")[:2]), "name": voice},
            "audioConfig": {"audioEncoding": "MP3"}, "enableTimePointing": ["SSML_MARK"],
        })).json()
        audio = base64.b64decode(j["audioContent"])
        dur = _mp3_seconds(audio)
        tp = {int(p["markName"]): p["timeSeconds"] for p in j.get("timepoints", [])}
        words = None
        if len(tp) == len(ws):
            words = [{"w": w, "s": tp[i], "e": tp.get(i + 1, dur)} for i, w in enumerate(ws)]
        return audio, "audio/mpeg", dur, words
    raise ProviderError(f"Unknown voice provider '{provider}'")


async def speak(sentences):
    """Narrate a list of sentences. Returns (bytes, mime, duration, words, estimated, usage)."""
    cfg = await component("voice")
    provider, voice = cfg["provider"], cfg.get("model", "")
    account = cfg.get("account")
    key = await route_key(cfg)
    if provider == "openrouter-connected":
        voices = await _connected_models(provider, "voice", key)
        if voice not in {v["id"] for v in voices}:
            raise ProviderError("Choose a published OpenRouter voice on the Models page.")
    if provider == "minimax" and voice not in {v["id"] for v in await minimax.voices(key)}:
        raise ProviderError("Choose a published MiniMax system voice on the Models page.")
    limit = {"elevenlabs": 2500, "openai": 3500, "google": 600, "openrouter-connected": 5000,
             "minimax": 3000}.get(provider, 100000)
    t0 = time.monotonic()
    parts, words, offset, estimated, mime = [], [], 0.0, False, "audio/mpeg"
    for chunk in _chunks(sentences, limit):
        if provider == "openrouter-connected":
            key = await key_for(provider, account)
        audio, mime, dur, ws = await _speak_chunk(provider, voice, key, chunk)
        if ws is None:
            ws, estimated = estimate_words(chunk, dur), True
        words += [{"w": w["w"], "s": round(w["s"] + offset, 3), "e": round(w["e"] + offset, 3)} for w in ws]
        parts.append(audio)
        offset += dur
    if provider in {"openrouter-connected", "minimax"} and len(parts) > 1:
        data = await asyncio.to_thread(_join_mp3, parts)
        if provider == "minimax":
            offset = _mp3_seconds(data)
            words = estimate_words(" ".join(sentences), offset)
    else:
        data = mock.join_wav(parts) if mime == "audio/wav" else b"".join(parts)
    usage = {"component": "voice", "task": "speak", "provider": provider, "model": voice,
             "seconds": round(time.monotonic() - t0, 2)}
    if provider != "minimax":
        usage["chars"] = sum(len(s) for s in sentences)
    else:
        usage["model"] = minimax.SPEECH_MODEL
    return data, mime, round(offset, 3), words, estimated, usage


# ---------------------------------------------------------------- model lists

async def _connected_models(provider, kind, key):
    if kind == "voice":
        url = f"{OPENROUTER}/audio/speech/models/{OPENROUTER_SPEECH}"
    else:
        urls = {"chatgpt": f"{connections.OPENAI_RESOURCE}/models", "grok": f"{GROK}/language-models"}
        url = urls.get(provider, f"{OPENROUTER}/models")
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            payload = _check_connected(await client.get(url, headers={"Authorization": f"Bearer {key}"}), provider).json()
        if kind == "voice":
            model = payload.get("data", payload)
            speech = next((out for out in model["output_modalities"] if out["type"] == "speech"), {})
            voice = speech.get("supported_parameters", {}).get("voice", {})
            return [{"id": v, "name": v} for v in voice.get("values", [])] if voice.get("type") == "enum" else []
        if provider == "chatgpt":
            return [{"id": m["slug"], "name": m["display_name"]} for m in payload["models"] if m["visibility"] == "list"]
        if provider == "grok":
            return [{"id": m["id"], "name": m["id"]} for m in payload["models"]
                    if "text" in m["input_modalities"] and "text" in m["output_modalities"]]
        return sorted(({"id": m["id"], "name": m.get("name", m["id"])} for m in payload["data"]), key=lambda m: m["id"])
    except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
        raise ProviderError(f"Could not load the {CONNECTED_ERRORS[provider][0]} catalog. Try again.") from None


async def list_models(provider, kind, billing=None):
    """Model ids (text) or voice ids (voice) the saved key can use."""
    if provider == "demo":
        return [{"id": "demo", "name": "Built-in demo (no key, placeholder content)"}]
    if kind in CAPABILITIES:
        model = CAPABILITY_MODELS[kind][provider]
        return [{"id": model, "name": model}]
    if provider == "minimax":
        if kind == "text":
            return [{"id": m, "name": m} for m in minimax.TEXT_MODELS]
        return await minimax.voices(await key_for(provider, billing=billing))
    key = await key_for(provider)
    if provider in CONNECTED_ERRORS:
        return await _connected_models(provider, kind, key)
    async with httpx.AsyncClient(timeout=30) as c:
        if kind == "voice":
            if provider == "openai":
                return [{"id": v, "name": v} for v in OPENAI_VOICES]
            if provider == "elevenlabs":
                j = _check(await c.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": key}), provider).json()
                return [{"id": v["voice_id"], "name": v.get("name", v["voice_id"])} for v in j.get("voices", [])]
            j = _check(await c.get("https://texttospeech.googleapis.com/v1/voices?languageCode=en-US",
                                   headers={"x-goog-api-key": key}), provider).json()
            return [{"id": v["name"], "name": v["name"]} for v in j.get("voices", [])]
        if provider == "anthropic":
            client = anthropic.AsyncAnthropic(api_key=key)
            return [{"id": m.id, "name": m.display_name} async for m in client.models.list()]
        if provider == "google":
            j = _check(await c.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                   headers={"x-goog-api-key": key}), provider).json()
            return [{"id": m["name"].removeprefix("models/"), "name": m.get("displayName", m["name"])}
                    for m in j.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
        url = "https://api.openai.com/v1/models" if provider == "openai" else "https://openrouter.ai/api/v1/models"
        j = _check(await c.get(url, headers={"Authorization": f"Bearer {key}"}), provider).json()
        return sorted(({"id": m["id"], "name": m.get("name", m["id"])} for m in j.get("data", [])), key=lambda m: m["id"])
