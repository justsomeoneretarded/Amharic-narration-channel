"""Find and acquire YouTube footage."""
from http.cookiejar import LoadError, MozillaCookieJar
import json
import os
import re
import shutil
import subprocess
import tempfile
import warnings
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import production
from .visuals import MAX_BYTES, context_overlap, describes_action, fetch


def video_url(value):
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc not in {"youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com"}:
        raise ValueError("Provide an HTTPS YouTube video link")
    if url.netloc == "youtu.be":
        video = url.path.strip("/")
    elif url.path == "/watch":
        video = parse_qs(url.query).get("v", [""])[0]
    else:
        match = re.fullmatch(r"/(?:shorts|live)/([^/]+)/?", url.path)
        video = match[1] if match else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        raise ValueError("Provide individual YouTube video links")
    return "https://www.youtube.com/watch?v=" + video


def normalize_cookie_export(contents):
    value = contents.strip().lstrip("\ufeff")
    if value.startswith(("[", "{")):
        rows = json.loads(value)
        if isinstance(rows, dict):
            rows = rows.get("cookies")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Expected a JSON array of browser cookies")
        lines = ["# Netscape HTTP Cookie File"]
        for row in rows:
            domain = row.get("domain", "")
            if not isinstance(domain, str) or not (
                domain.lstrip(".").lower() == "youtube.com" or domain.lower().endswith(".youtube.com")
            ):
                continue
            expires = row.get("expirationDate", row.get("expires"))
            fields = [
                ("#HttpOnly_" if row.get("httpOnly") else "") + domain,
                "TRUE" if domain.startswith(".") else "FALSE",
                row.get("path") or "/", "TRUE" if row.get("secure") else "FALSE",
                str(int(expires)) if isinstance(expires, (int, float)) and expires > 0 else "0",
                row.get("name"), row.get("value"),
            ]
            if any(not isinstance(field, str) or any(c in field for c in "\t\r\n") for field in fields):
                raise ValueError("Invalid browser cookie fields")
            lines.append("\t".join(fields))
        return "\n".join(lines)
    if "\n" not in value and r"\n" in value:
        value = value.replace(r"\r\n", "\n").replace(r"\n", "\n").replace(r"\t", "\t")
    markdown = value.startswith(r"\# Netscape HTTP Cookie File")
    lines = []
    for line in value.splitlines():
        if markdown:
            line = line.removesuffix("\\").replace(r"\#", "#").replace(r"\_", "_")
        if line.strip() and (not line.startswith("#") or line.startswith("#HttpOnly_")) and "\t" not in line:
            columns = line.split(maxsplit=6)
            if len(columns) == 7:
                line = "\t".join(columns)
            elif len(columns) == 6:
                line = "\t".join([*columns, ""])
        lines.append(line)
    return "\n".join(lines)


def prepare_cookies(path, contents):
    if not contents.strip():
        return []
    if len(contents.encode()) >= 48_000:
        raise ValueError("YOUTUBE_COOKIES must be a YouTube cookies.txt export under 48 KB")
    path.touch(mode=0o600, exist_ok=False)
    try:
        path.write_text(normalize_cookie_export(contents) + "\n", encoding="utf-8")
        jar = MozillaCookieJar(str(path))
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=r"http\.cookiejar bug!")
            jar.load(ignore_discard=True, ignore_expires=True)
        for cookie in list(jar):
            domain = cookie.domain.lstrip(".").lower()
            if domain != "youtube.com" and not domain.endswith(".youtube.com"):
                jar.clear(cookie.domain, cookie.path, cookie.name)
        if not list(jar):
            raise ValueError("Cookie export contains no YouTube cookies")
        jar.save(ignore_discard=True, ignore_expires=True)
    except (LoadError, OSError, ValueError):
        path.unlink(missing_ok=True)
        raise ValueError("YOUTUBE_COOKIES must be a Netscape or browser JSON YouTube cookie export") from None
    return ["--cookies", str(path)]


def command(args, cookies, timeout):
    environment = {key: value for key, value in os.environ.items()
                   if key not in {"YOUTUBE_COOKIES", "GEMINI_API_KEY"}}
    return subprocess.run([
        "yt-dlp", "--ignore-config", "--no-playlist", "--no-progress",
        "--socket-timeout", "12", "--retries", "1", "--js-runtimes", "node",
        *cookies, *args,
    ], timeout=timeout, capture_output=True, env=environment, check=False)


class YouTubeAccessError(RuntimeError):
    """The download endpoint requested verification or refused access."""


def fetch_video(url, output, cookies):
    try:
        fetch_on_route(url, output, cookies)
    except YouTubeAccessError:
        proxy = os.getenv("YTDLP_FALLBACK_PROXY", "")
        if not proxy:
            raise
        print("Direct YouTube access was challenged. Trying the WARP route.", flush=True)
        fetch_on_route(url, output, cookies, ["--proxy", proxy])
        print("YouTube download succeeded over WARP.", flush=True)


def fetch_on_route(url, output, cookies, route=()):
    # Match the original repo's native downloader: accept any supported source
    # container, then remux locally for the Amharic editor.
    with tempfile.TemporaryDirectory(prefix="youtube-", dir=output.parent) as staged:
        source = Path(staged) / "source.%(ext)s"
        result = command([
            *route, "--max-filesize", "150M",
            "-f", "bv[height<=720]/b[height<=720]",
            "-o", str(source), url,
        ], cookies, 150)
        if result.returncode == 0:
            candidates = [p for p in Path(staged).glob("source.*")
                          if p.suffix in {".mp4", ".webm", ".mkv", ".mov"} and
                          0 < p.stat().st_size <= 150_000_000]
            if candidates:
                production.ffmpeg("-i", str(candidates[0]), "-map", "0:v:0", "-an",
                                  "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                                  "-movflags", "+faststart", str(output))
                return
    detail = result.stderr.decode(errors="replace").casefold()
    for markers, reason in (
        (("not a bot", "not a robot"), "YouTube requested bot verification"),
        (("sign in", "cookies are no longer valid", "login required"), "YouTube requested sign-in"),
        (("403", "forbidden"), "the video server refused access (HTTP 403)"),
    ):
        if any(marker in detail for marker in markers):
            raise YouTubeAccessError(reason)
    for markers, reason in (
        (("requested format is not available", "no video formats"), "no compatible video format"),
        (("larger than max-filesize", "exceeds", "max-filesize"), "the video exceeded the download limit"),
    ):
        if any(marker in detail for marker in markers):
            raise RuntimeError(reason)
    errors = [line for line in result.stderr.decode(errors="replace").splitlines()
              if line.startswith("ERROR:")]
    safe = re.sub(r"https?://[^\s]+", "[URL]", errors[-1]) if errors else ""
    safe = re.sub(r"[^ -~]", " ", safe)[:220]
    raise RuntimeError(f"yt-dlp could not download the video{': ' + safe if safe else ''}")


def archive_copy(identifier, directory):
    """Try the public Archive item that mirrors this exact YouTube ID."""
    from urllib.parse import quote
    from urllib.error import URLError

    item = "youtube-" + identifier
    try:
        record = json.loads(fetch(f"https://archive.org/metadata/{item}", 2_000_000))
        for entry in record.get("files", []):
            name = entry.get("name", "")
            size = str(entry.get("size", ""))
            if not name.lower().endswith((".mp4", ".webm")) or not size.isdecimal():
                continue
            if not 0 < int(size) <= MAX_BYTES or entry.get("private") in ("true", True):
                continue
            target = directory / f"archive-{identifier}{'.mp4' if name.lower().endswith('.mp4') else '.webm'}"
            source = f"https://archive.org/download/{item}/{quote(name, safe='')}"
            production.write_bytes(target, fetch(source, MAX_BYTES), production.inspect)
            return target, f"https://archive.org/details/{item}"
    except (URLError, RuntimeError, ValueError, OSError):
        pass
    return None



def metadata(args, cookies):
    result = command(["--dump-single-json", *args], cookies, 25)
    if result.returncode:
        raise RuntimeError("YouTube could not return search or video metadata")
    return json.loads(result.stdout)


def relevance(row, specific, context):
    if row.get("is_live") or row.get("live_status") in {"is_live", "is_upcoming"}:
        return 0
    if any(describes_action(term, row) for term in specific):
        return 2
    if any(context_overlap(term, row) for term in (*specific, *context)):
        return 1
    return 0


def discover(episode, directory, occupied):
    pending = [(str(index), scene) for index, scene in enumerate(episode["scenes"], 1)
               if str(index) not in occupied and (scene.get("media_search") or scene.get("media_context"))]
    if not pending:
        return {}
    if not shutil.which("yt-dlp"):
        print("Skipping automatic YouTube search because yt-dlp is unavailable", flush=True)
        return {}
    assets = {}
    used = {row.get("url") for row in occupied.values() if isinstance(row, dict)}
    cookie_file = directory / "youtube-cookies.txt"
    cookies = prepare_cookies(cookie_file, os.getenv("YOUTUBE_COOKIES", ""))
    try:
        for index, scene in pending:
            print(f"Searching YouTube for scene {index}", flush=True)
            specific = scene.get("media_search", [])
            context = scene.get("media_context", [])
            results = {}
            for term in dict.fromkeys([*specific, *context]):
                try:
                    hits = metadata(["--flat-playlist", f"ytsearch15:{term}"], cookies).get("entries") or []
                except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                    print(f"YouTube scene {index}, {term!r}: search unavailable", flush=True)
                    continue
                print(f"YouTube scene {index}, {term!r}: {len(hits)} raw results", flush=True)
                for hit in hits:
                    identifier = (hit or {}).get("id", "")
                    if re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier):
                        results.setdefault(identifier, hit)
            print(f"YouTube scene {index}: {len(results)} unique results before checks", flush=True)
            ranked = []
            for identifier, row in results.items():
                url = "https://www.youtube.com/watch?v=" + identifier
                score = relevance(row, specific, context)
                if score and url not in used:
                    ranked.append((score, identifier, url, row))
            ranked.sort(key=lambda candidate: candidate[0], reverse=True)
            shortlist = ranked[:6]
            print(f"YouTube scene {index}: {len(ranked)} ranked matches; "
                  f"trying up to {len(shortlist)} direct downloads", flush=True)
            for _, identifier, url, row in shortlist:
                output = directory / f"youtube-auto-{index}-{identifier}.mp4"
                mirror_url = None
                try:
                    fetch_video(url, output, cookies)
                except (RuntimeError, subprocess.TimeoutExpired) as error:
                    reason = str(error) if isinstance(error, RuntimeError) else "download timed out"
                    print(f"YouTube scene {index}, {identifier}: {reason}", flush=True)
                    mirror = archive_copy(identifier, directory)
                    if not mirror:
                        continue
                    output, mirror_url = mirror
                try:
                    if not any(s["codec_type"] == "video" for s in production.inspect(output)["streams"]):
                        continue
                except (RuntimeError, ValueError):
                    continue
                assets[index] = {
                    "path": str(output), "url": url,
                    "type": "Internet Archive mirror" if mirror_url else "YouTube footage",
                    **({"acquired_from": mirror_url} if mirror_url else {}),
                    "credit": f"{row.get('title') or identifier} — {row.get('uploader') or 'YouTube'}",
                    "license": row.get("license") or "License not reported",
                }
                used.add(url)
                print(f"Selected YouTube footage for scene {index}: {identifier}", flush=True)
                break
            if shortlist and index not in assets:
                print(f"YouTube scene {index}: no relevant candidate could be downloaded and decoded", flush=True)
    finally:
        cookie_file.unlink(missing_ok=True)
    return assets


def download(urls, directory, occupied, scene_count):
    urls = list(map(video_url, urls))
    available = [str(index) for index in range(1, scene_count + 1) if str(index) not in occupied]
    if len(urls) > len(available):
        raise ValueError("Provide at most one YouTube video link per scene without supplied footage")
    if not urls:
        return {}
    cookie_file = directory / "youtube-cookies.txt"
    cookies = prepare_cookies(cookie_file, os.getenv("YOUTUBE_COOKIES", ""))
    assets = {}
    try:
        for index, url in zip(available, urls):
            print(f"Downloading supplied footage for scene {index}", flush=True)
            output = directory / f"youtube-{index}.mp4"
            try:
                fetch_video(url, output, cookies)
            except FileNotFoundError:
                raise RuntimeError("Install yt-dlp to use YouTube footage") from None
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"YouTube download timed out for scene {index}") from None
            assets[index] = {"path": str(output), "credit": "YouTube footage",
                             "license": "Supplied by the operator for reuse", "url": url}
    finally:
        cookie_file.unlink(missing_ok=True)
    return assets
