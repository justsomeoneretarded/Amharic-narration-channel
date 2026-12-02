"""Compare basic Gemini generation and Search grounding using the configured key."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .providers import secret


def probe(model, grounded, key):
    payload = {
        "contents": [{"parts": [{"text": "What is the spotlight effect? Answer in one sentence."
                                        + (" Use Google Search and cite a source." if grounded else "")}]}],
        "generationConfig": {"maxOutputTokens": 512},
    }
    if grounded:
        payload["tools"] = [{"google_search": {}}]
    request = Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        json.dumps(payload).encode(), {"Content-Type": "application/json", "x-goog-api-key": key},
    )
    label = f"{model}, {'Google Search' if grounded else 'plain text'}"
    try:
        with urlopen(request, timeout=45) as response:
            result = json.load(response)
        candidates = result.get("candidates", [])
        supports = candidates[0].get("groundingMetadata", {}).get("groundingSupports", []) if candidates else []
        print(f"{label}: HTTP 200" + (f", {len(supports)} grounded citations" if grounded else ""), flush=True)
    except HTTPError as error:
        details = json.load(error).get("error", {})
        print(f"{label}: HTTP {error.code} {details.get('status', '')}", flush=True)
        for entry in details.get("details", []):
            for violation in entry.get("violations", []):
                for field in ("quotaMetric", "quotaId", "quotaValue"):
                    if field in violation:
                        print(f"  {field} = {violation[field]}", flush=True)
    except (URLError, TimeoutError):
        print(f"{label}: request timed out or could not connect", flush=True)


if __name__ == "__main__":
    key = secret("GEMINI_API_KEY")
    for model in dict.fromkeys((os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite"), "gemini-3.5-flash-lite")):
        for grounded in (False, True):
            probe(model, grounded, key)
