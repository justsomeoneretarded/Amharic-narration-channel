"""Command line entry point for Amharic video production."""
import argparse
import json
import os
import sys
import tempfile
import wave
from pathlib import Path

from . import footage_story, production, providers, visuals as commons_visuals, youtube

DELIVERABLES = (
    "final.mp4", "thumbnail.jpg", "captions.am.srt", "narration.wav",
    "episode.json", "research.json", "sources.json", "youtube.json", "description.txt", "quality.json", "contact-sheet.jpg",
)
VOICES = ("Charon", "Kore", "Puck", "Fenrir", "Orus", "Aoede")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topic", help="Any title or subject in English or Amharic")
    parser.add_argument("--brief", default="", help="Angle, audience, or details to cover")
    parser.add_argument("--minutes", type=float, default=5)
    parser.add_argument("--episode", type=Path, help="Use an existing or reviewed script JSON")
    parser.add_argument("--plan-only", action="store_true", help="Produce the script and research for review")
    parser.add_argument("--voice", choices=VOICES, default=VOICES[0])
    parser.add_argument("--illustrate", action=argparse.BooleanOptionalAction, default=False,
                        help="Generate illustrations for scenes without supplied visuals")
    parser.add_argument("--source-visuals", action=argparse.BooleanOptionalAction, default=True,
                        help="Source directly relevant Wikimedia Commons and Internet Archive footage for uncovered scenes")
    parser.add_argument("--media", type=Path, help="JSON manifest of your footage, stills, or music")
    parser.add_argument("--youtube-url", action="append", default=[],
                        help="YouTube clip cleared for reuse; repeat to fill scenes in order")
    parser.add_argument("--precise-captions", action="store_true",
                        help="Record separate subtitle cues and measure their start and end times")
    parser.add_argument("--output", type=Path, default=Path("work/output"))
    parser.add_argument("--cache", type=Path, default=Path("work/cache"))
    args = parser.parse_args()
    if bool(args.episode) == bool(args.topic and args.topic.strip()):
        parser.error("Provide exactly one of --topic or --episode")
    if not 0.5 <= args.minutes <= 20:
        parser.error("--minutes must be between 0.5 and 20")
    try:
        produce(args)
    except (ValueError, RuntimeError, OSError, EOFError, wave.Error) as error:
        print(f"Production failed: {error}", file=sys.stderr)
        return 1
    return 0


def produce(args, fixture=None):
    output = args.output.resolve()
    if output.exists():
        raise ValueError(f"Output already exists: {output}. Choose a new output directory.")
    cache = args.cache.resolve()
    if cache == output or output in cache.parents:
        raise ValueError("Set the cache outside the output directory")
    cache.mkdir(parents=True, exist_ok=True)
    footage_first = not args.episode and not args.plan_only and args.source_visuals and not args.illustrate
    model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    if footage_first:
        episode = None
    elif args.episode:
        episode = production.validate(json.loads(args.episode.read_text(encoding="utf-8")))
        research_path = args.episode.with_name("research.json")
        evidence = json.loads(research_path.read_text(encoding="utf-8")) if research_path.is_file() else {}
    else:
        key = production.cache_key("wikipedia-writing-v5", args.topic, args.brief, args.minutes, model)
        cached = cache / (key + ".json")
        if cached.is_file():
            plan = json.loads(cached.read_text(encoding="utf-8"))
            episode, evidence = production.validate(plan["episode"]), plan["evidence"]
        else:
            print("Gathering source excerpts", flush=True)
            episode, evidence = providers.write_episode(args.topic, args.brief, args.minutes, model)
            episode = production.validate(episode)
            production.save_json(cached, {"episode": episode, "evidence": evidence})
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".amharic-", dir=output.parent) as stage:
        tmp = Path(stage)
        delivery = tmp / "delivery"
        delivery.mkdir()
        if footage_first:
            episode, evidence, music, visuals = footage_story.produce_story(args, cache, tmp, model)
        else:
            music, visuals = production.load_media(args.media, len(episode["scenes"]))
        production.save_json(tmp / "episode.json", episode)
        production.save_json(tmp / "research.json", evidence)
        if not args.plan_only:
            print("Creating Amharic narration and timed subtitles", flush=True)
            precise = getattr(args, "precise_captions", False)
            timeline = production.narrate(episode, args.voice, cache, tmp, fixture, precise)
            if not footage_first:
                visuals.update(youtube.download(getattr(args, "youtube_url", []), tmp, visuals, len(timeline)))
            if not footage_first and getattr(args, "source_visuals", False):
                visuals.update(commons_visuals.discover(episode, timeline, visuals, cache))
                visuals.update(youtube.discover(episode, tmp, visuals))
                missing = [str(index) for index in range(1, len(timeline) + 1) if str(index) not in visuals]
                if missing and not args.illustrate:
                    raise ValueError("No matching source footage for scenes " + ", ".join(missing)
                                     + ". Supply matching footage or explicitly enable illustrations.")
            records = production.render(episode, timeline, music, visuals, args.illustrate, cache, tmp)
            production.package(episode, records, music, tmp, args.minutes, precise)
        files = ("episode.json", "research.json") if args.plan_only else DELIVERABLES
        for name in files:
            (tmp / name).rename(delivery / name)
        delivery.rename(output)
    print(f"Delivery ready at {output}")


if __name__ == "__main__":
    raise SystemExit(main())
