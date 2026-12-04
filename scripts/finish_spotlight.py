import json
from pathlib import Path
import re
import shutil
import subprocess

from amharic_video import production as p

work = Path("work").resolve()
voice = work / "experiment-cut"
picture = work / "experiment-alternate"
out = work / "spotlight-final"
out.mkdir(parents=True, exist_ok=True)
fps = 24
# Frame ranges confirmed against the encoded picture and the black-frame scan.
ranges = [(96, 279), (315, 725), (840, 950)]
filter_parts = [
    f"[0:v]trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS[v{index}]"
    for index, (first, last) in enumerate(ranges)
]
labels = "".join(f"[v{index}]" for index in range(len(ranges)))
filters = ";".join(filter_parts + [f"{labels}concat=n={len(ranges)}:v=1:a=0[out]"])
p.ffmpeg("-i", str(picture / "final.mp4"), "-i", str(voice / "final.mp4"),
         "-filter_complex", filters, "-map", "[out]", "-map", "1:a:0",
         "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
         "-c:a", "copy", "-movflags", "+faststart", str(out / "final.mp4"))
for name in ("captions.am.srt", "episode.json", "research.json", "narration.wav"):
    shutil.copyfile(voice / name, out / name)

metadata = json.loads((voice / "youtube.json").read_text())
metadata["description"] = metadata["description"].replace("Supplied by the operator for reuse", "License not reported")
metadata["description"] = metadata["description"].replace("YouTube footage", "Spotlight Effect Experiment — Sam Kepple")
p.save_json(out / "youtube.json", metadata)
(out / "description.txt").write_text(metadata["description"] + "\n", encoding="utf-8")
sources = json.loads((voice / "sources.json").read_text())
alt_rows = json.loads((picture / "sources.json").read_text())["visuals"]
shots = []
output_frame = 0
for first, last in ranges:
    for row in alt_rows:
        a, b = round(row["start_seconds"] * fps), round(row["end_seconds"] * fps)
        start, end = max(a, first), min(b, last)
        if start >= end:
            continue
        visual = dict(row["visual"])
        source_start = visual["source_start_seconds"] + (start - a) / fps
        visual.update(type="YouTube demonstration footage", credit="Spotlight Effect Experiment — Sam Kepple",
                      license="License not reported", source_start_seconds=round(source_start, 3),
                      source_end_seconds=round(source_start + (end - start) / fps, 3))
        shots.append({"start_seconds": round(output_frame / fps, 3), "end_seconds": round(
            (output_frame + end - start) / fps, 3), "visual": visual})
        output_frame += end - start
sources["visuals"] = shots
p.save_json(out / "sources.json", sources)
episode = json.loads((out / "episode.json").read_text())
for scene in episode["scenes"]:
    scene.pop("footage_ids", None)
p.save_json(out / "episode.json", episode)
font = p.run("fc-match", "-f", "%{file}", "Noto Sans Ethiopic:style=Bold").strip()
shutil.copyfile(font, work / "font.ttf")
(work / "overlay.txt").write_text(episode["thumbnail_text"], encoding="utf-8")
p.ffmpeg("-filter_threads", "1", "-ss", "0.5", "-i", str(out / "final.mp4"),
         "-vf", "drawbox=x=40:y=470:w=1200:h=185:color=0x111827@0.72:t=fill," + p.draw_text(82, 515, 56),
         "-frames:v", "1", "-update", "1", "-q:v", "3", str(out / "thumbnail.jpg"), cwd=work)
p.ffmpeg("-filter_threads", "1", "-i", str(out / "final.mp4"),
         "-vf", f"fps={6 / (703 / fps):.8f},scale=320:180,tile=3x2:padding=4:margin=4",
         "-frames:v", "1", "-update", "1", str(out / "contact-sheet.jpg"))
audit = subprocess.run(
    ["ffmpeg", "-nostdin", "-hide_banner", "-xerror", "-i", str(out / "final.mp4"),
     "-vf", "blackdetect=d=0.4:pix_th=0.12:pic_th=0.88",
     "-af", "loudnorm=I=-16:TP=-1.5:LRA=8:print_format=json", "-f", "null", "-"],
    capture_output=True, text=True, check=True,
)
black = re.findall(r"black_duration:([\d.]+)", audit.stderr)
if black:
    raise RuntimeError(f"Final cut still contains dark intervals: {black}")
loud = json.loads(re.findall(r'\{\s*"input_i".*?\}', audit.stderr, re.S)[-1])
quality = json.loads((voice / "quality.json").read_text())
actual = float(p.inspect(out / "final.mp4")["format"]["duration"])
assert abs(actual - 703 / 24) < 0.05
assert abs(shots[-1]["end_seconds"] - actual) < 0.05
quality.update(duration_seconds=actual, shot_count=len(shots), black_intervals_seconds=[],
               final_audio_lufs=float(loud["input_i"]), final_audio_true_peak_dbfs=float(loud["input_tp"]),
               visual_types=[row["visual"]["type"] for row in shots])
p.save_json(out / "quality.json", quality)
print(json.dumps(quality))
