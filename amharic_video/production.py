"""Render timed narration, scenes, and the YouTube delivery package."""
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from textwrap import wrap

from . import providers

RATE = 24000
FPS = 24


def run(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr[-3000:]}")
    return result.stdout


def ffmpeg(*args, cwd=None):
    return run("ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args, cwd=cwd)


def inspect(path):
    return json.loads(run("ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)))


def save_json(path, data):
    write_bytes(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def write_bytes(path, data, check=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            result = check(temp) if check else None
            temp.replace(path)
            return result
        finally:
            temp.unlink(missing_ok=True)


def cache_key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def amharic(value, label, maximum):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValueError(f"{label} must be a string of 1–{maximum} characters")
    if not any("\u1200" <= character <= "\u135a" for character in value):
        raise ValueError(f"{label} must contain Amharic text")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{label} must be on one line")
    return value.strip()


def validate(episode):
    if not isinstance(episode, dict):
        raise ValueError("Episode must be a JSON object")
    for field, size in (("title", 100), ("description", 3500), ("thumbnail_text", 34)):
        episode[field] = amharic(episode.get(field), field, size)
    tags = episode.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 60 for tag in tags):
        raise ValueError("tags must be a list of short strings")
    sources = episode.get("sources")
    if not isinstance(sources, list) or not sources or any(
        not isinstance(source, dict)
        or not isinstance(source.get("title"), str)
        or not isinstance(source.get("url"), str)
        or not re.fullmatch(r"https?://[^\s]+", source["url"])
        for source in sources
    ):
        raise ValueError("Provide at least one research source with a title and an HTTP(S) URL")
    scenes = episode.get("scenes")
    if not isinstance(scenes, list) or not 2 <= len(scenes) <= 80:
        raise ValueError("Episode must contain 2–80 scenes")
    for index, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict):
            raise ValueError(f"Scene {index} must be an object")
        scene["heading"] = amharic(scene.get("heading"), f"Scene {index} heading", 44)
        if not isinstance(scene.get("visual"), str) or not 1 <= len(scene["visual"].strip()) <= 1200:
            raise ValueError(f"Scene {index} needs a visual description")
        cues = scene.get("cues")
        if not isinstance(cues, list) or not 1 <= len(cues) <= 50:
            raise ValueError(f"Scene {index} needs 1–50 cues")
        scene["cues"] = [amharic(cue, f"Scene {index} cue", 85) for cue in cues]
    episode["tags"] = tags
    return episode


def read_wave(path):
    with wave.open(str(path)) as stream:
        if (stream.getframerate(), stream.getsampwidth(), stream.getnchannels()) != (RATE, 2, 1):
            raise ValueError("Expected a 24 kHz, 16-bit, mono narration WAV")
        frames = stream.readframes(stream.getnframes())
        if len(frames) != 2 * stream.getnframes() or not any(frames):
            raise ValueError("Narration WAV is incomplete or silent")
        return frames


def timecode(sample, separator=","):
    milliseconds = round(sample * 1000 / RATE)
    seconds, fraction = divmod(milliseconds, 1000)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{fraction:03d}"


def narration_batches(episode):
    batch = []
    words = 0
    for index, scene in enumerate(episode["scenes"]):
        for cue in scene["cues"]:
            cue_words = len(cue.split())
            if batch and words + cue_words > 300:
                yield batch
                batch, words = [], 0
            batch.append((index, cue))
            words += cue_words
    if batch:
        yield batch


def record_batch(text, voice, model, cache, tmp, fixture):
    if fixture:
        return read_wave(fixture)
    path = cache / (cache_key("gemini-speech-batch-v1", model, voice, text) + ".wav")
    if path.exists():
        return read_wave(path)
    raw = tmp / "gemini.wav"
    raw.write_bytes(providers.synthesize(text, voice, model))
    normalized = tmp / "gemini-normalized.wav"
    ffmpeg("-i", str(raw), "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", str(normalized))
    return write_bytes(path, normalized.read_bytes(), read_wave)


def narrate(episode, voice, cache, tmp, fixture=None):
    subtitles, scenes = [], []
    position = 0
    model = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
    batches = list(narration_batches(episode))
    with wave.open(str(tmp / "narration.wav"), "wb") as master:
        master.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for number, batch in enumerate(batches, 1):
            print(f"Recording narration section {number}/{len(batches)} with {model}", flush=True)
            text = "\n".join(cue for _, cue in batch)
            try:
                frames = record_batch(text, voice, model, cache, tmp, fixture)
            except providers.DailyQuotaExceeded:
                if model != "gemini-3.8-flash-tts":
                    raise
                model = "gemini-3.8-flash-lite-tts"
                print(f"Using {model} for remaining sections after the daily TTS limit", flush=True)
                frames = record_batch(text, voice, model, cache, tmp, fixture)
            master.writeframes(frames)
            samples = len(frames) // 2
            weights = [len(cue) for _, cue in batch]
            total_weight = sum(weights)
            elapsed = 0
            start = position
            for (index, cue), weight in zip(batch, weights):
                elapsed += weight
                end = position + round(samples * elapsed / total_weight)
                subtitles.append((start, end, cue))
                if len(scenes) <= index:
                    scenes.append((start, end))
                else:
                    scenes[index] = (scenes[index][0], end)
                start = end
            position += samples
    srt = [
        f"{i}\n{timecode(start)} --> {timecode(end)}\n" + "\n".join(wrap(cue, 44))
        for i, (start, end, cue) in enumerate(subtitles, 1)
    ]
    (tmp / "captions.am.srt").write_text("\n\n".join(srt) + "\n", encoding="utf-8")
    return scenes


def load_media(manifest, count):
    if not manifest:
        return None, {}
    rows = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(rows, dict) or set(rows) - {"music", "scenes"}:
        raise ValueError("Media manifest accepts music and scenes")
    music = rows.get("music")
    visuals = rows.get("scenes", {})
    if not isinstance(visuals, dict) or set(visuals) - {str(i) for i in range(1, count + 1)}:
        raise ValueError("Media scenes must be keyed by valid one-based scene numbers")
    for row in [*visuals.values(), *([music] if music is not None else [])]:
        if not isinstance(row, dict) or any(
            not isinstance(row.get(key), str) or not row[key].strip()
            for key in ("path", "credit", "license")
        ):
            raise ValueError("Each media item requires path, credit, and license")
        path = (manifest.parent / row["path"]).resolve()
        if not path.is_file():
            raise ValueError(f"Media file is missing: {path}")
        row["path"] = str(path)
    return music, visuals


def visual_input(asset, image, seconds):
    if asset:
        path = asset["path"]
        visual = next((s for s in inspect(path)["streams"] if s["codec_type"] == "video"), None)
        if visual is None:
            raise ValueError(f"No video or image stream in {path}")
        return ["-i", path], (
            "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2:color=0x111827,setsar=1,"
            f"fps={FPS},tpad=stop_mode=clone:stop_duration={seconds:.4f}"
        )
    if image:
        return ["-i", str(image)], (
            "scale=1700:956:force_original_aspect_ratio=increase,crop=1600:900,"
            f"zoompan=z='min(1.0+0.0004*on,1.12)':x='iw/2-iw/zoom/2':"
            f"y='ih/2-ih/zoom/2':d={math.ceil(seconds * FPS)}:s=1280x720:fps={FPS},setsar=1"
        )
    return ["-f", "lavfi", "-i", f"color=c=0x111827:s=1280x720:r={FPS}"], (
        "drawbox=x=0:y=0:w=26:h=720:color=0xF5B65C:t=fill,"
        "drawbox=x=110:y=435:w=150:h=6:color=0xF5B65C:t=fill"
    )


def draw_text(x, y, size):
    return (
        f"drawtext=fontfile=font.ttf:textfile=overlay.txt:expansion=none:"
        f"x={x}:y={y}:fontsize={size}:fontcolor=white:line_spacing=10"
    )


def render(episode, scenes, music, visuals, generate, cache, tmp):
    font = run("fc-match", "-f", "%{file}", "Noto Sans Ethiopic:style=Bold").strip()
    if "Ethiopic" not in Path(font).name:
        raise ValueError("Install the Noto Sans Ethiopic font")
    shutil.copyfile(font, tmp / "font.ttf")
    records = []
    first_image = None
    image_model = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image-preview")
    previous_frame = 0
    for i, (scene, (start, end)) in enumerate(zip(episode["scenes"], scenes), 1):
        print(f"Rendering scene {i}/{len(scenes)}", flush=True)
        asset = visuals.get(str(i))
        image = None
        if generate and asset is None:
            image = cache / (cache_key("gemini-illustration-v1", image_model, scene["visual"]) + ".img")
            if not image.exists():
                content = providers.illustrate(scene["visual"], image_model)
                if not content.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                    raise ValueError("Gemini did not return a PNG or JPEG")
                write_bytes(image, content)
            first_image = first_image or image
        frames = math.ceil(end * FPS / RATE) - previous_frame
        previous_frame += frames
        inputs, video_filter = visual_input(asset, image, frames / FPS)
        if asset is None and image is None:
            (tmp / "overlay.txt").write_text("\n".join(wrap(scene["heading"], 22)), encoding="utf-8")
            video_filter += "," + draw_text(105, 258, 56)
        ffmpeg("-filter_threads", "1", *inputs, "-vf", video_filter, "-frames:v", str(frames), "-an",
               "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
               f"scene-{i:03}.mp4", cwd=tmp)
        records.append({
            "scene": i, "heading": scene["heading"], "start_seconds": round(start / RATE, 3),
            "end_seconds": round(end / RATE, 3),
            "visual": ({key: value for key, value in asset.items() if key != "path"} if asset else
                       {"type": "AI illustration" if image else "Amharic title card"}),
        })
    (tmp / "scenes.txt").write_text(
        "".join(f"file scene-{i:03}.mp4\n" for i in range(1, len(scenes) + 1)), encoding="utf-8"
    )
    inputs = ["-f", "concat", "-safe", "1", "-i", "scenes.txt", "-i", "narration.wav"]
    normalize = "highpass=f=70,loudnorm=I=-16:TP=-1.5:LRA=8"
    if music:
        inputs += ["-stream_loop", "-1", "-i", music["path"], "-filter_complex",
                   f"[1:a]{normalize},aresample=48000,asplit[voice][key];"
                   "[2:a]aresample=48000,volume=0.12[bed];"
                   "[bed][key]sidechaincompress=threshold=0.025:ratio=8:release=300[ducked];"
                   "[voice][ducked]amix=inputs=2:duration=first:normalize=0,"
                   "alimiter=limit=0.84:level=0[audio]", "-map", "0:v:0", "-map", "[audio]"]
    else:
        inputs += ["-map", "0:v:0", "-map", "1:a:0", "-af", normalize]
    ffmpeg(*inputs, "-c:v", "copy", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
           "-movflags", "+faststart", "-shortest", "final.mp4", cwd=tmp)

    (tmp / "overlay.txt").write_text("\n".join(wrap(episode["thumbnail_text"], 17)), encoding="utf-8")
    if first_image:
        thumbnail_input = ["-i", str(first_image)]
    elif visuals:
        thumbnail_input = ["-i", next(iter(visuals.values()))["path"]]
    else:
        thumbnail_input = ["-f", "lavfi", "-i", "color=c=0x1C3148:s=1280x720"]
    filters = (
        "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
        "drawbox=x=0:y=0:w=iw:h=ih:color=0x111827@0.62:t=fill,"
        "drawbox=x=88:y=257:w=10:h=204:color=0xF5B65C:t=fill," + draw_text(116, 255, 76)
    )
    ffmpeg("-filter_threads", "1", *thumbnail_input, "-vf", filters, "-frames:v", "1",
           "-update", "1", "-q:v", "3", "thumbnail.jpg", cwd=tmp)
    return records


def package(episode, records, music, tmp, target_minutes):
    movie = inspect(tmp / "final.mp4")
    streams = {stream["codec_type"]: stream for stream in movie["streams"]}
    if not {"video", "audio"} <= streams.keys():
        raise RuntimeError("Output is missing an audio or video stream")
    video, audio = streams["video"], streams["audio"]
    if (video["codec_name"], video["width"], video["height"], audio["codec_name"]) != ("h264", 1280, 720, "aac"):
        raise RuntimeError("Output video format does not match the delivery settings")
    ffmpeg("-xerror", "-i", str(tmp / "final.mp4"), "-f", "null", "-")
    seconds = float(movie["format"]["duration"])
    expected = records[-1]["end_seconds"]
    if abs(seconds - expected) > 0.25 or abs(float(audio["duration"]) - expected) > 0.25:
        raise RuntimeError(f"Rendered duration {seconds:.2f}s differs from narration timeline {expected:.2f}s")
    thumbnail = tmp / "thumbnail.jpg"
    if thumbnail.stat().st_size > 2_000_000:
        raise RuntimeError("Thumbnail exceeds the 2 MB upload limit")
    sources = episode["sources"]
    save_json(tmp / "sources.json", {"research": sources, "visuals": records,
                                    "music": {k: v for k, v in music.items() if k != "path"} if music else None})
    chapters = []
    for row in records:
        start = int(row["start_seconds"])
        if start <= seconds - 10 and (not chapters or start >= int(chapters[-1]["start_seconds"]) + 10):
            chapters.append(row)
    lines = [episode["description"]]
    if len(chapters) >= 3:
        lines.append("\n".join(
            f"{timecode(int(row['start_seconds']) * RATE)[:8]} {row['heading']}" for row in chapters
        ))
    attribution = [f"{row['title']}: {row['url']}" for row in sources]
    credits = [row["visual"] for row in records if "credit" in row["visual"]] + ([music] if music else [])
    credit_lines = list(dict.fromkeys(
        f"{row['credit']} ({row['license']})" + (f" {row['url']}" if row.get("url") else "")
        for row in credits
    ))
    if any(row["visual"].get("type") == "AI illustration" for row in records):
        credit_lines.append("አንዳንድ ሥዕላዊ ማብራሪያዎች በሰው ሰራሽ አስተውሎት ተዘጋጅተዋል።")
    if credit_lines:
        lines.append("የሚዲያ ምስጋና\n" + "\n".join(credit_lines))
    description = "\n\n".join(lines)
    if len(description.encode()) > 5000:
        raise ValueError("Description plus required media credits exceeds 5000 bytes; shorten it or the credits")
    source_heading = "\n\nምንጮች\n"
    included = []
    for line in attribution:
        candidate = description + source_heading + "\n".join([*included, line])
        if len(candidate.encode()) <= 5000:
            included.append(line)
    if included:
        description += source_heading + "\n".join(included)
    tags = []
    tag_length = 0
    for tag in dict.fromkeys(episode["tags"]):
        length = len(tag) + (2 if " " in tag else 0) + bool(tags)
        if tag_length + length <= 500:
            tags.append(tag)
            tag_length += length
    save_json(tmp / "youtube.json", {
        "title": episode["title"], "description": description, "tags": tags, "language": "am",
        "contains_ai_illustrations": any(row["visual"].get("type") == "AI illustration" for row in records),
    })
    (tmp / "description.txt").write_text(description + "\n", encoding="utf-8")
    save_json(tmp / "quality.json", {
        "duration_seconds": seconds, "target_minutes": target_minutes,
        "within_20_percent_of_target": abs(seconds - target_minutes * 60) <= target_minutes * 12,
        "caption_timing": "Estimated within measured narration sections",
        "has_audio_and_video": True, "decoded_successfully": True, "scene_count": len(records),
        "illustrated_or_supplied_scenes": sum(row["visual"].get("type") != "Amharic title card" for row in records),
    })
