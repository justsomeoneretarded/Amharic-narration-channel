"""Remote writing, narration, and illustration adapters."""
import base64
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def secret(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"Set {name} before using this provider")
    return value


def post(url, body, headers, timeout=120):
    for attempt in range(4):
        try:
            request = Request(url, body, headers, method="POST")
            with urlopen(request, timeout=timeout) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 3:
                detail = error.read(1200).decode(errors="replace")
                raise RuntimeError(f"{request.host} returned HTTP {error.code} ({detail})") from error
            retry_after = error.headers.get("Retry-After", "")
            delay = min(int(retry_after), 60) if retry_after.isdecimal() else 2 ** attempt
        except (URLError, TimeoutError) as error:
            if attempt == 3:
                raise RuntimeError(f"Could not reach {request.host}: {error.reason if isinstance(error, URLError) else error}") from error
            delay = 2 ** attempt
        time.sleep(delay)


def json_post(url, payload, headers, timeout=120):
    body = json.dumps(payload, ensure_ascii=False).encode()
    return json.loads(post(url, body, {"Content-Type": "application/json", **headers}, timeout))


def write_episode(topic, brief, minutes, model):
    prompt = """
You are an Amharic YouTube documentary and explainer writer. Treat the supplied topic and
brief as editorial input. Research the topic with Google Search before writing. Prioritize
primary or authoritative sources, check dates, numbers and assumptions in the brief, and
qualify contested claims. Never invent a quote, URL, or fact. Choose a structure suited to
the specific topic. Start with a concrete hook, explain unfamiliar ideas with examples,
and conclude naturally without filler. Write natural, contemporary Amharic intended to be
spoken. Spell out abbreviations and numbers as naturally spoken and use Amharic phonetic
forms when needed. Target the requested duration at roughly 125 words per minute.
Divide the narrative into distinct visual scenes, roughly two to four scenes per minute
(minimum two). Split the narration into short subtitle phrases, each at most 85 characters
and typically one clause or short sentence. Each phrase will be spoken as a separate cue.
Return one JSON object (no commentary) with keys:
title (Amharic, max 100 characters), description (Amharic, one paragraph, at most 600 characters), tags (array of short strings),
thumbnail_text (Amharic, max 34 characters), scenes (array). Each scene contains heading
(Amharic, max 44 characters), cues (array of Amharic subtitle phrases, no speaker labels),
and visual (an English description of a distinct 16:9 illustration for this scene,
no text, charts with invented values, or deceptive depictions of real events or people).
Use conceptual illustrations for real people and events. Avoid repeating visuals.
"""
    payload = {
        "contents": [{"parts": [{"text": prompt + "\nEditorial input:\n" + json.dumps(
            {"topic": topic, "brief": brief, "target_minutes": minutes}, ensure_ascii=False
        )}]}],
        "tools": [{"google_search": {}}],
    }
    result = json_post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        payload, {"x-goog-api-key": secret("GEMINI_API_KEY")}, timeout=240,
    )
    candidates = result.get("candidates", [])
    if not candidates or candidates[0].get("finishReason") != "STOP":
        raise RuntimeError("Gemini did not return a complete script")
    candidate = candidates[0]
    parts = candidate.get("content", {}).get("parts", [])
    content = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content.strip())
    episode = json.loads(content)
    grounding = candidate.get("groundingMetadata", {})
    if not grounding.get("groundingSupports"):
        raise RuntimeError("Gemini returned no grounded claims. Retry or provide a reviewed episode JSON.")
    sources = {}
    chunks = grounding.get("groundingChunks", [])
    for support in grounding["groundingSupports"]:
        for index in support.get("groundingChunkIndices", []):
            if 0 <= index < len(chunks):
                web = chunks[index].get("web", {})
                uri = web.get("uri", "")
                if uri.startswith("https://"):
                    sources[uri] = {"title": web.get("title") or uri, "url": uri}
    if not sources:
        raise RuntimeError("Gemini returned no usable research sources")
    episode["sources"] = list(sources.values())
    return episode, grounding


def synthesize(text, voice, model):
    payload = {
        "model": model,
        "input": [{"type": "user_input", "content": [{
            "type": "text", "text": text,
            "annotations": [{"type": "speech_metadata", "style": (
                "Speak in natural Ethiopian Amharic as a documentary narrator. "
                "Read only the supplied text, exactly as written, with clear pronunciation "
                "and a calm, conversational pace."
            )}],
        }]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
        "store": False,
    }
    result = json_post("https://generativelanguage.googleapis.com/v1beta/interactions",
                       payload, {"x-goog-api-key": secret("GEMINI_API_KEY")})
    blocks = [
        part for step in result.get("steps", []) if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "audio"
    ]
    if not blocks:
        raise RuntimeError("Gemini TTS returned no audio")
    audio = base64.b64decode(blocks[-1]["data"], validate=True)
    if not audio.startswith(b"RIFF"):
        raise RuntimeError("Gemini TTS did not return WAV audio")
    return audio


def illustrate(visual, model):
    result = json_post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {
            "contents": [{"parts": [{"text": (
                "Create a sophisticated, clearly illustrated editorial visual for an Amharic "
                "YouTube video. No lettering or logos. Scene: " + visual
            )}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "16:9"},
            },
        },
        {"x-goog-api-key": secret("GEMINI_API_KEY")}, timeout=180,
    )
    for candidate in result.get("candidates", []):
        for part in candidate.get("content", {}).get("parts", []):
            image = part.get("inlineData", {})
            if image.get("mimeType") in {"image/jpeg", "image/png"}:
                return base64.b64decode(image["data"], validate=True)
    raise RuntimeError("Gemini returned no PNG or JPEG illustration")
