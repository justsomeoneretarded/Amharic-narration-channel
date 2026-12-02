"""Collect reference excerpts directly from Wikipedia in the topic's language."""
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER_AGENT = "AmharicNarrationChannel/0.1 (https://github.com/justsomeoneretarded/Amharic-narration-channel)"


def query(language, **params):
    query_string = urlencode({"action": "query", "format": "json", "formatversion": 2, **params})
    request = Request(f"https://{language}.wikipedia.org/w/api.php?{query_string}",
                      headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                return json.load(response)["query"]
        except HTTPError as error:
            if attempt == 2 or error.code not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"Wikipedia research returned HTTP {error.code}") from error
        except (URLError, TimeoutError) as error:
            if attempt == 2:
                raise RuntimeError("Could not reach Wikipedia for research") from error
        time.sleep(2 ** attempt)


def collect(topic):
    languages = ("am", "en") if re.search(r"[\u1200-\u137f]", topic) else ("en",)
    sources = []
    search_term = " ".join(topic.split()[:12])
    for language in languages:
        hits = query(language, list="search", srsearch=search_term, srlimit=5)["search"]
        if not hits:
            continue
        pages = query(language, pageids="|".join(str(hit["pageid"]) for hit in hits),
                      prop="extracts|info", inprop="url", explaintext=1,
                      exlimit="max", exintro=1, exchars=6000)["pages"]
        by_id = {page["pageid"]: page for page in pages if page.get("extract") and page.get("fullurl")}
        for hit in hits:
            page = by_id.get(hit["pageid"])
            if page and not page.get("extract", "").endswith("may refer to:"):
                sources.append({
                    "title": page["title"], "url": page["fullurl"],
                    "extract": page["extract"][:6000], "language": language,
                })
        if sources:
            break
    if not sources:
        raise RuntimeError("Wikipedia returned no usable reference excerpts. Try a more specific topic or a reviewed episode.")
    return sources
