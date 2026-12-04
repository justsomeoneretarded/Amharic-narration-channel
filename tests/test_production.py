import json
import math
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
import wave

from amharic_video.cli import DELIVERABLES, produce
from amharic_video.production import ffmpeg, inspect

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "spotlight.json"


class ProductionTest(unittest.TestCase):
    def test_complete_render_with_supplied_visual_and_music(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            voice = root / "voice.wav"
            with wave.open(str(voice), "wb") as stream:
                stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                stream.writeframes(b"".join(
                    struct.pack("<h", int(3000 * math.sin(2 * math.pi * 240 * n / 24000)))
                    for n in range(62400)
                ))
            still = root / "still.jpg"
            ffmpeg("-filter_threads", "1", "-f", "lavfi", "-i", "color=blue:s=640x480",
                   "-frames:v", "1", "-update", "1", str(still))
            media = root / "media.json"
            media.write_text(json.dumps({
                "scenes": {"1": {"path": "still.jpg", "credit": "Test illustration", "license": "Test"}},
                "music": {"path": "voice.wav", "credit": "Test audio", "license": "Test"},
            }), encoding="utf-8")
            output = root / "output"
            produce(SimpleNamespace(
                output=output, cache=root / "cache", episode=EXAMPLE, media=media,
                plan_only=False, voice="Charon", illustrate=False, minutes=0.5,
            ), fixture=voice)
            self.assertEqual({file.name for file in output.iterdir()}, set(DELIVERABLES))
            self.assertAlmostEqual(float(inspect(output / "final.mp4")["format"]["duration"]), 2.6, delta=0.12)
            captions = (output / "captions.am.srt").read_text(encoding="utf-8")
            self.assertIn(" --> 00:00:02,600", captions)
            self.assertIn("ቡና", captions)
            metadata = json.loads((output / "youtube.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["language"], "am")
            self.assertIn("Test illustration", metadata["description"])
            self.assertIn("10.1037", metadata["description"])

    def test_illustrated_episode_without_music(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            voice = root / "voice.wav"
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=300:duration=0.5:sample_rate=24000", str(voice))
            png = root / "image.png"
            ffmpeg("-filter_threads", "1", "-f", "lavfi", "-i", "color=gold:s=1536x1024",
                   "-frames:v", "1", "-threads:v", "1", "-update", "1", str(png))
            output = root / "output"
            with patch("amharic_video.providers.illustrate", return_value=png.read_bytes()) as illustrate:
                produce(SimpleNamespace(
                    output=output, cache=root / "cache", episode=EXAMPLE, media=None,
                    plan_only=False, voice="Kore", illustrate=True, minutes=0.5,
                ), fixture=voice)
            self.assertEqual(illustrate.call_count, 2)
            metadata = json.loads((output / "youtube.json").read_text(encoding="utf-8"))
            self.assertTrue(metadata["contains_ai_illustrations"])
            self.assertEqual(inspect(output / "thumbnail.jpg")["streams"][0]["width"], 1280)

    def test_precise_caption_timing_uses_individual_recordings(self):
        from unittest.mock import patch
        from amharic_video.production import narrate

        episode = {"scenes": [{"cues": ["የመጀመሪያ ሐረግ", "ሁለተኛ ሐረግ"]}]}
        with tempfile.TemporaryDirectory() as directory, patch(
            "amharic_video.production.record_batch", side_effect=[b"\x01\0" * 24000, b"\x01\0" * 48000]
        ) as record:
            root = Path(directory)
            self.assertEqual(narrate(episode, "Kore", root, root, precise=True), [(0, 72000)])
            self.assertIn("00:00:01,000 --> 00:00:03,000",
                          (root / "captions.am.srt").read_text(encoding="utf-8"))
            self.assertEqual([call.args[0] for call in record.call_args_list], episode["scenes"][0]["cues"])
