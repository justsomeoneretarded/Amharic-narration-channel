"""Find and acquire YouTube footage."""
from http.cookiejar import LoadError, MozillaCookieJar
import json
import os
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

from . import production
from .visuals import describes_action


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


def prepare_cookies(path, contents):
    if not contents.strip():
        return []
    if len(contents.encode()) >= 48_000:
        raise ValueError("YOUTUBE_COOKIES must be a YouTube cookies.txt export under 48 KB")
    path.touch(mode=0o600, exist_ok=False)
    try:
        path.write_text(contents.strip() + "\n", encoding="utf-8")
        jar = MozillaCookieJar(str(path))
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
        raise ValueError("YOUTUBE_COOKIES must be a Netscape-format YouTube cookies.txt export") from None
    return ["--cookies", str(path)]


def command(args, cookies, timeout):
    environment = {key: value for key, value in os.environ.items()
                   if key not in {"YOUTUBE_COOKIES", "GEMINI_API_KEY"}}
    return subprocess.run([
        "yt-dlp", "--ignore-config", "--no-playlist", "--no-progress",
        "--socket-timeout", "12", "--retries", "1", "--js-runtimes", "node",
        *cookies, *args,
    ], timeout=timeout, capture_output=True, env=environment, check=False)


def fetch_video(url, output, cookies):
    result = command([
        "--max-filesize", "150M",
        "-f", "bv[ext=mp4][height<=720]/b[ext=mp4][height<=720]",
        "-o", str(output), url,
    ], cookies, 150)
    return result.returncode == 0 and output.is_file()


def metadata(args, cookies):
    result = command(["--dump-single-json", *args], cookies, 25)
    if result.returncode:
        raise RuntimeError("YouTube could not return search or video metadata")
    return json.loads(result.stdout)


def reusable_candidate(row, term):
    if row.get("is_live") or row.get("live_status") in {"is_live", "is_upcoming"}:
        return False
    license_name = str(row.get("license") or "").casefold()
    return ("creative commons attribution" in license_name or license_name.startswith("cc by ")) and (
        describes_action(term, {"title": row.get("title") or "", "description": row.get("description") or ""})
    )


def discover(episode, directory, occupied):
    pending = [(str(index), scene) for index, scene in enumerate(episode["scenes"], 1)
               if str(index) not in occupied and scene.get("media_search")]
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
            for term in scene["media_search"][:2]:
                try:
                    hits = metadata(["--flat-playlist", f'ytsearch3:"{term}"'], cookies).get("entries", [])
                except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                    print(f"YouTube search unavailable for scene {index}", flush=True)
                    break
                for hit in hits:
                    identifier = (hit or {}).get("id", "")
                    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier):
                        continue
                    url = "https://www.youtube.com/watch?v=" + identifier
                    if url in used:
                        continue
                    output = directory / f"youtube-auto-{index}-{identifier}.mp4"
                    try:
                        row = metadata([url], cookies)
                        if not reusable_candidate(row, term) or not fetch_video(url, output, cookies):
                            continue
                        if not any(s["codec_type"] == "video" for s in production.inspect(output)["streams"]):
                            continue
                    except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                        continue
                    assets[index] = {
                        "path": str(output), "url": url, "type": "YouTube footage",
                        "credit": f"{row['title']} — {row.get('uploader') or 'YouTube'}",
                        "license": row["license"],
                    }
                    used.add(url)
                    break
                if index in assets:
                    break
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
                downloaded = fetch_video(url, output, cookies)
            except FileNotFoundError:
                raise RuntimeError("Install yt-dlp to use YouTube footage") from None
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"YouTube download timed out for scene {index}") from None
            if not downloaded:
                raise RuntimeError(f"YouTube download failed for scene {index}: {url}")
            assets[index] = {"path": str(output), "credit": "YouTube footage",
                             "license": "Supplied by the operator for reuse", "url": url}
    finally:
        cookie_file.unlink(missing_ok=True)
    return assets
