"""Find reusable footage for narration scenes."""
import html
import json
import math
import re
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote, urlencode, urlsplit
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
            "license": license_name or "License not reported",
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
    if len(phrase.split()) < 2:
        return False
    needle = f" {phrase} "
    return any(needle in f" {words(details.get(field) or '')} " for field in ("title", "description"))


def context_overlap(term, details):
    ignored = {"the", "and", "with", "for", "about", "into", "while", "from", "video", "footage"}
    def keywords(value):
        return {word for word in re.findall(r"[a-z0-9]{3,}", (value or "").casefold())
                if word not in ignored}
    query = keywords(term)
    if not query:
        return False
    if len(query) == 1:
        return query <= keywords(details.get("title"))
    for field in ("title", "description"):
        matches = query & keywords(details.get(field))
        if len(matches) >= max(2, math.ceil(len(query) * 0.6)):
            return True
    return False


def archive_candidates(term):
    phrase = " ".join(re.findall(r"[a-zA-Z0-9]+", term))
    params = {"q": f'mediatype:movies AND "{phrase}"', "rows": 8, "output": "json",
              "fl[]": ["identifier", "title", "description", "creator", "licenseurl"]}
    search = json.loads(fetch("https://archive.org/advancedsearch.php?" + urlencode(params, doseq=True), 750_000))
    for row in search.get("response", {}).get("docs", []):
        identifier = row.get("identifier", "")
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", identifier):
            continue
        details = {field: plain(" ".join(row[field]) if isinstance(row.get(field), list)
                                else str(row.get(field) or ""))
                   for field in ("title", "description", "creator", "licenseurl")}
        if not describes_action(term, details):
            continue
        license_url = details["licenseurl"]
        rights = re.fullmatch(
            r"https?://creativecommons\.org/(licenses/by|publicdomain/zero|publicdomain/mark)/(\d\.\d)/?",
            license_url,
        )
        names = {"licenses/by": "CC BY", "publicdomain/zero": "CC0", "publicdomain/mark": "Public domain mark"}
        license_name = f"{names[rights[1]]} {rights[2]}" if rights else license_url
        record = json.loads(fetch(f"https://archive.org/metadata/{identifier}", 2_000_000))
        for item in record.get("files", []):
            name = item.get("name", "")
            size = str(item.get("size", ""))
            if name.lower().endswith((".mp4", ".webm")) and size.isdecimal() and 0 < int(size) <= MAX_BYTES:
                yield True, {
                    "url": f"https://archive.org/details/{identifier}",
                    "credit": f"{details['title']} — {details['creator'] or 'Internet Archive'}",
                    "license": license_name or "License not reported", "license_url": license_url,
                    "type": "Internet Archive footage",
                }, f"https://archive.org/download/{identifier}/{quote(name, safe='')}"
                break


def scene_candidates(term, scene_index):
    for name, provider in (
        ("Wikimedia Commons", lambda: (
            row for row in candidates(f'"{term}" filetype:video')
            if row[0] and describes_action(term, row[1])
        )),
        ("Internet Archive", lambda: archive_candidates(term)),
    ):
        try:
            yield from provider()
        except (URLError, OSError, ValueError):
            print(f"Could not search {name} for scene {scene_index}", flush=True)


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
                searches[term] = list(scene_candidates(term, index))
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
