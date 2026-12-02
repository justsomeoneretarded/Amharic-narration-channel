"""Find reusable Wikimedia Commons footage for narration scenes."""
import html
import json
import math
import re
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from . import production
from .research import USER_AGENT

COMMONS = "https://commons.wikimedia.org/w/api.php"
MAX_BYTES = 25_000_000


def fetch(url, limit):
    with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=12) as response:
        if int(response.headers.get("Content-Length") or 0) > limit:
            raise ValueError("Wikimedia file exceeds size limit")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Wikimedia file exceeds size limit")
    return data


def plain(value):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value)).split())


def candidates(term):
    params = {
        "action": "query", "format": "json", "formatversion": 2,
        "generator": "search", "gsrsearch": term, "gsrnamespace": 6, "gsrlimit": 9,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1280,
        "iiextmetadatafilter": "LicenseShortName|LicenseUrl|Artist|ObjectName|ImageDescription",
    }
    result = json.loads(fetch(f"{COMMONS}?{urlencode(params)}", 750_000))
    pages = result.get("query", {}).get("pages", [])
    for page in sorted(pages, key=lambda row: row.get("index", 999)):
        info = (page.get("imageinfo") or [{}])[0]
        metadata = {key: plain(row.get("value", "")) for key, row in info.get("extmetadata", {}).items()}
        license_name = metadata.get("LicenseShortName", "")
        license_url = metadata.get("LicenseUrl", "")
        if not re.fullmatch(r"CC BY \d\.\d|CC0(?: \d\.\d)?|Public domain|PDM", license_name, re.I):
            continue
        mime = info.get("mime", "")
        video = mime in {"video/webm", "video/mp4", "video/ogg"}
        if not video and mime not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        if video and info.get("size", MAX_BYTES + 1) > MAX_BYTES:
            continue
        if info.get("width", 0) < 480 or not info.get("height"):
            continue
        url = (info.get("thumburl") if not video else None) or info.get("url", "")
        address = urlsplit(url)
        if address.scheme != "https" or address.hostname != "upload.wikimedia.org":
            continue
        yield video, {
            "url": info["descriptionurl"],
            "credit": f"{metadata.get('ObjectName') or page['title']} — {metadata.get('Artist') or 'Wikimedia Commons'}",
            "license": license_name,
            "description": metadata.get("ImageDescription", ""),
            "title": page["title"],
            "license_url": license_url,
            "type": "Wikimedia footage" if video else "Wikimedia photo",
        }, url


def describes_action(term, details):
    """Require the action phrase in the source's own title or description."""
    def words(value):
        return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))

    phrase = words(term)
    if len(phrase.split()) < 3:
        return False
    needle = f" {phrase} "
    return any(needle in f" {words(details.get(field, ''))} " for field in ("title", "description"))


def discover(episode, timeline, supplied, cache):
    assets = {}
    seen = {row.get("url") for row in supplied.values()}
    searches = {}
    for index, scene in enumerate(episode["scenes"], 1):
        number = str(index)
        if number in supplied:
            continue
        start, end = timeline[index - 1]
        desired = min(3, max(1, math.ceil((end - start) / (production.RATE * 6))))
        selected = []
        terms = scene.get("media_search") or []
        for term in terms:
            if term not in searches:
                try:
                    searches[term] = [
                        row for row in candidates(f'"{term}" filetype:video')
                        if row[0] and describes_action(term, row[1])
                    ]
                except (URLError, OSError, ValueError):
                    print(f"Could not search Wikimedia Commons for scene {index}", flush=True)
                    searches[term] = []
            for _, credit, url in searches[term]:
                if credit["url"] in seen:
                    continue
                path = cache / (production.cache_key("commons-v1", url) + Path(urlsplit(url).path).suffix)
                try:
                    if not path.is_file():
                        production.write_bytes(path, fetch(url, MAX_BYTES), production.inspect)
                    if not any(s["codec_type"] == "video" for s in production.inspect(path)["streams"]):
                        continue
                except (URLError, OSError, ValueError, RuntimeError):
                    continue
                selected.append({**{key: value for key, value in credit.items() if key != "description"}, "path": str(path)})
                seen.add(credit["url"])
                print(f"Selected {credit['type']} for scene {index}", flush=True)
                if len(selected) == desired:
                    break
            if len(selected) == desired:
                break
        if selected:
            assets[number] = selected
    return assets
