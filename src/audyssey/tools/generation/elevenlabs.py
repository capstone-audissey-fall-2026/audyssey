"""Text-to-sound-effects generation through the ElevenLabs API (no GPU).

Same call as SoundPilot (`text_to_sound_effects`, 0.5-30 s per clip). Each span is
generated at its own length and placed on a silent track as long as the video;
a source without spans gets one clip for the whole video.
"""

from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import numpy as np

from audyssey.contracts import SourcePlan, Span
from audyssey.media import extract_audio, probe, read_wav, write_wav
from audyssey.settings import Settings

URL = "https://api.elevenlabs.io/v1/sound-generation"
MIN_S, MAX_S = 0.5, 30.0
MAX_SPANS = 16  # one paid call per span
TIMEOUT_S = 60.0


def _clip(text: str, seconds: float, out: Path, key: str, timeout: float) -> np.ndarray:
    try:
        response = httpx.post(
            URL,
            headers={"xi-api-key": key},
            json={"text": text, "duration_seconds": min(max(seconds, MIN_S), MAX_S)},
            timeout=timeout,
        )
    except httpx.RequestError as exc:
        # Transport messages can carry the request; name only the error type.
        raise RuntimeError(f"ElevenLabs request failed: {type(exc).__name__}") from None
    if not response.is_success:
        # The body may echo the request; keep only the status.
        raise RuntimeError(
            f"ElevenLabs sound generation failed: {response.status_code}"
        )
    mp3 = out.with_suffix(".mp3")
    mp3.write_bytes(response.content)
    return read_wav(extract_audio(mp3, out, mono=True))[:, 0]


def generate(video: Path, plan: SourcePlan, out: Path, seed: int) -> Path:
    """Same signature as the internal generator; ElevenLabs has no seed, so retries differ anyway."""
    del seed
    settings = Settings()
    if not settings.elevenlabs_api_key:
        raise RuntimeError("AUDYSSEY_ELEVENLABS_API_KEY is not set")
    duration, _ = probe(video)
    samples = round(duration * 48000)
    track = np.zeros(samples, dtype=np.float32)
    spans = plan.spans or [Span(start=0, end=min(duration, MAX_S))]
    if len(spans) > MAX_SPANS:
        raise RuntimeError(
            f"ElevenLabs: at most {MAX_SPANS} spans per source (paid calls)"
        )
    with TemporaryDirectory() as tmp:
        for i, span in enumerate(spans):
            start, end = (
                round(span.start * 48000),
                min(samples, round(span.end * 48000)),
            )
            if end <= start:
                continue
            audio = _clip(
                plan.description,
                span.end - span.start,
                Path(tmp) / f"{i}.wav",
                settings.elevenlabs_api_key,
                TIMEOUT_S,
            )
            length = min(end - start, len(audio))
            track[start : start + length] = audio[:length]
    return write_wav(out, track.reshape(-1, 1))
