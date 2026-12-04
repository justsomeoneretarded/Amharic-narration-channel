# Amharic Narration Channel

Produce YouTube videos in Amharic from an open-ended topic and an optional editorial brief. The same pipeline works for biographies, religious and cultural history, company stories, technology explainers, psychology, philosophy, and other narration topics. Enter the topic in English or Amharic.

The workflow carries forward the production stages from [History of Countries](https://github.com/justsomeoneretarded/history-of-countries). The pipeline fetches Wikipedia reference excerpts directly, then Gemini uses those excerpts to write a scene-based Amharic script with a structure suited to the topic. Gemini TTS reads the original Amharic script. Narration cues are grouped into speech requests to conserve quota. Caption timestamps are estimated within each recorded section. For measured caption timing, enable **precise_captions** or pass `--precise-captions` to record each cue separately. This uses one Gemini speech request per cue and is best suited to short episodes. If the default voice model reaches its daily limit, the pipeline tries Gemini Flash Lite TTS with the same voice. FFmpeg assembles the scenes, mixes optional music under the voice, and checks that the finished video decodes and that its duration matches the narration.

For a fresh topic in full footage mode, the pipeline first plans short searches for
separate visible actions and reactions, downloads candidates, and asks Gemini to
review sampled frames from timestamped excerpts. The editor seeks to the selected source offsets. Gemini writes the Amharic script against IDs for the footage
that passed review. Reviewed episode files and explicit illustration mode keep their own workflows.

## Run from GitHub Actions

1. In this repo, open **Settings → Secrets and variables → Actions**. Add `GEMINI_API_KEY` for research, scriptwriting, narration, and optional Gemini illustrations. If your supplied YouTube footage requires a session, save a Netscape-format or browser JSON YouTube cookie export as the optional `YOUTUBE_COOKIES` secret.
2. Open **Actions → Produce Amharic video → Run workflow**. Enter a topic, optional brief and target duration. Choose a Gemini voice, such as Charon or Kore.
3. Select **full** for a rendered video or **plan** for the script and research alone. Full production first uses supplied visuals, then looks for Wikimedia Commons and Internet Archive clips whose own metadata describes the specific scene action. For scenes still missing footage, the pipeline searches YouTube with both specific and broader scene queries, requesting 15 results per query and logging the returned counts. It ranks specific matches first and records license metadata when available. If no match is found, the full run stops unless you explicitly enable scene illustrations. For deliberately text-only drafts, disable sourcing and illustrations locally with `--no-source-visuals --no-illustrate`. Review the selected visuals and media credits before uploading.
4. Download **amharic-youtube-delivery** from the completed run. Upload the video, thumbnail and captions in YouTube Studio and copy the title, description and tags from the package.

Example topic **How Bitcoin works**. Example brief **Follow a single transaction from one wallet to another and explain what miners verify for viewers with no technical background.**

The default writing model is `gemini-3.1-flash-lite`. Set the repository variable `GEMINI_MODEL` to another Gemini text model if your project needs a different model. Duration is an editorial target. The delivered runtime is measured after rendering and recorded in `quality.json`. Successful provider responses are cached so a rerun with the same inputs can reuse completed work while the cache is available.

To render a reviewed script already in the repo, leave **topic** blank and enter its filename in **episode**, for example `spotlight.json`. This starts from the script and skips live research.

The TTS model defaults to `gemini-3.8-flash-tts`, the same model used by History of Countries. Illustration generation defaults to `gemini-3.1-flash-image-preview`. Override either with the Actions variable or local environment variable `GEMINI_TTS_MODEL` or `GEMINI_IMAGE_MODEL`.

## Run locally

Use Python 3.11 or later, FFmpeg with `libx264` and `drawtext`, FFprobe, fontconfig and Noto Sans Ethiopic. On Ubuntu, install `ffmpeg fonts-noto-core fontconfig`. Export the provider credentials as environment variables.

```bash
python -m amharic_video.cli --topic "How the Presbyterian tradition formed" \
  --brief "Explain its origins and how church governance works" \
  --minutes 6 --plan-only --output work/presbyterian-plan
```

Review or edit the Amharic script in `work/presbyterian-plan/episode.json`. Then render it with the same Gemini key.

```bash
python -m amharic_video.cli --episode work/presbyterian-plan/episode.json \
  --minutes 6 --illustrate --output work/presbyterian-delivery
```

A reviewed episode can also be authored manually. See [examples/spotlight.json](examples/spotlight.json) for the format. Use a new output directory for each delivery and keep the same cache to resume completed provider work.

### Bring footage, artwork, or music

Use `--media media.json` locally, or enter a checked-in manifest path in the workflow’s **media** input. Paths are relative to the manifest. Scene numbers start at 1. Supply media you have permission to use and include its attribution and license. The editor trims clips to fit scenes, holds the last frame of short clips, fits still images into frame, and mixes music underneath the narrator. With `--illustrate`, the image provider fills scenes that have no supplied asset.

```json
{
  "scenes": {
    "1": {
      "path": "media/opening.mp4",
      "credit": "Channel production",
      "license": "Original footage"
    }
  },
  "music": {
    "path": "media/bed.wav",
    "credit": "Channel production",
    "license": "Original music"
  }
}
```

To use footage from YouTube, supply individual links you have permission to reuse in the workflow’s **youtube_urls** input, separated by spaces. Locally, install `yt-dlp[default]` and Node.js for automatic YouTube search. To supply clips yourself, repeat `--youtube-url` for each link. Clips fill scenes in order where no local visual was supplied. GitHub Actions starts a local YouTube proof-of-origin provider and prepares the same Cloudflare WARP fallback used by History of Countries. A challenged direct download retries through WARP when that route is ready. Cookies can authenticate YouTube search and downloads and are kept out of the cache and delivery.

## Delivery package

| File | Contents |
| --- | --- |
| `final.mp4` | 1280×720 H.264 video with AAC audio |
| `thumbnail.jpg` | 1280×720 thumbnail with an Amharic headline |
| `captions.am.srt` | Timed Amharic subtitles for upload as a separate track |
| `narration.wav` | Unmixed narration master |
| `youtube.json`, `description.txt` | Title, description, tags, eligible chapters and credits |
| `episode.json`, `research.json` | Editable script and source excerpts and research notes |
| `sources.json`, `quality.json`, `contact-sheet.jpg` | Shot credits, reported loudness and black frames, and a six-frame review sheet |

Run `python -m unittest discover -s tests -v` to exercise the render and package stages with deterministic local fixtures.
