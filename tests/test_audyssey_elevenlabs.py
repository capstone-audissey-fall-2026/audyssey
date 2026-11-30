import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import numpy as np

from audyssey.contracts import SourcePlan, Span
from audyssey.media import read_wav
from audyssey.tools.generation import elevenlabs
from tests.audyssey_media import make_video


def mp3(seconds: float) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "a.mp3"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", str(out)],
            check=True,
        )
        return out.read_bytes()


class ElevenLabsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.video = make_video(self.root / "clip.mp4")
        self.calls = []

        def post(url, headers, json, timeout):
            self.calls.append((url, headers, json))
            return httpx.Response(200, content=mp3(json["duration_seconds"]))

        patcher = patch.object(elevenlabs.httpx, "post", post)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_spans_are_generated_at_their_length_and_placed(self):
        plan = SourcePlan(name="d", kind="sfx", description="drums",
                          spans=[Span(start=0.5, end=1.0), Span(start=2.0, end=2.2)])
        with patch.dict(os.environ, AUDYSSEY_ELEVENLABS_API_KEY="k"):
            out = elevenlabs.generate(self.video, plan, self.root / "t.wav", 1)
        track = read_wav(out)[:, 0]
        self.assertEqual(len(track), round(3 * 48000))  # make_video is 3 s
        self.assertEqual([c[2]["duration_seconds"] for c in self.calls], [0.5, 0.5])  # 0.2 s rounds up to 0.5
        self.assertEqual(self.calls[0][2]["text"], "drums")
        self.assertEqual(self.calls[0][1], {"xi-api-key": "k"})
        self.assertTrue(np.all(track[: round(0.5 * 48000)] == 0))
        self.assertTrue(np.any(track[round(0.5 * 48000): round(1.0 * 48000)] != 0))
        self.assertTrue(np.all(track[round(1.0 * 48000): round(2.0 * 48000)] == 0))
        self.assertTrue(np.all(track[round(2.2 * 48000):] == 0))

    def test_no_spans_fills_the_video_and_no_key_fails(self):
        plan = SourcePlan(name="w", kind="ambience", description="wind")
        with patch.dict(os.environ, AUDYSSEY_ELEVENLABS_API_KEY="k"):
            elevenlabs.generate(self.video, plan, self.root / "t.wav", 1)
        self.assertEqual(self.calls[0][2]["duration_seconds"], 3.0)
        with patch.dict(os.environ, AUDYSSEY_ELEVENLABS_API_KEY=""), self.assertRaisesRegex(RuntimeError, "API_KEY"):
            elevenlabs.generate(self.video, plan, self.root / "t.wav", 1)

    def test_api_error_keeps_only_the_status(self):
        def fail(url, headers, json, timeout):
            return httpx.Response(401, content=b'{"detail": "bad key k"}')

        plan = SourcePlan(name="w", kind="ambience", description="wind")
        with patch.object(elevenlabs.httpx, "post", fail), patch.dict(os.environ, AUDYSSEY_ELEVENLABS_API_KEY="k"):
            with self.assertRaises(RuntimeError) as ctx:
                elevenlabs.generate(self.video, plan, self.root / "t.wav", 1)
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn("bad key", str(ctx.exception))
