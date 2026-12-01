"""Acquire operator-supplied YouTube footage for the opening scenes."""
from http.cookiejar import LoadError, MozillaCookieJar
import os
import re
import subprocess
from urllib.parse import parse_qs, urlsplit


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


def download(urls, directory, occupied, scene_count):
    urls = list(map(video_url, urls))
    available = [str(index) for index in range(1, scene_count + 1) if str(index) not in occupied]
    if len(urls) > len(available):
        raise ValueError("Provide at most one YouTube video link per scene without supplied footage")
    if not urls:
        return {}
    cookie_file = directory / "youtube-cookies.txt"
    cookies = prepare_cookies(cookie_file, os.getenv("YOUTUBE_COOKIES", ""))
    environment = {key: value for key, value in os.environ.items()
                   if key not in {"YOUTUBE_COOKIES", "GEMINI_API_KEY"}}
    assets = {}
    try:
        for index, url in zip(available, urls):
            print(f"Downloading supplied footage for scene {index}", flush=True)
            output = directory / f"youtube-{index}.mp4"
            try:
                download_result = subprocess.run([
                    "yt-dlp", "--ignore-config", "--no-playlist", "--no-progress",
                    "--socket-timeout", "20", "--retries", "2", "--max-filesize", "150M",
                    "-f", "bv[ext=mp4][height<=720]/b[ext=mp4][height<=720]",
                    "-o", str(output), *cookies, url,
                ], timeout=240, capture_output=True, env=environment, check=False)
            except FileNotFoundError:
                raise RuntimeError("Install yt-dlp to use YouTube footage") from None
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"YouTube download timed out for scene {index}") from None
            if download_result.returncode or not output.is_file():
                raise RuntimeError(f"YouTube download failed for scene {index}: {url}")
            assets[index] = {"path": str(output), "credit": "YouTube footage",
                             "license": "Supplied by the operator for reuse", "url": url}
    finally:
        cookie_file.unlink(missing_ok=True)
    return assets
