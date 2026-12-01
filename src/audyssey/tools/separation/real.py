from functools import cache
from importlib import import_module
from pathlib import Path
from threading import Lock

import numpy as np

from audyssey.contracts import SourcePlan
from audyssey.media import read_wav, write_wav
from audyssey.settings import Settings

# shortcut: one GPU model per process, one call at a time; batch or queue if throughput matters
_model_lock = Lock()


@cache
def _load():
    settings = Settings()
    try:
        torch = import_module("torch")
        sam = import_module("sam_audio")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "SAM Audio is not installed: install the gpu/ environment"
        ) from exc
    # Rankers and the span predictor are ~4.4B of small's 5.8B params and are built in
    # SAMAudio.__init__ (the stock Judge ranker loads facebook/sam-audio-judge). Skip or
    # rebuild them via config overrides; they are not in the checkpoint, so loading
    # stays strict.
    overrides: dict[str, object] = {}
    model_class = sam.SAMAudio
    if settings.sam_audio_reranking_candidates == 1:
        overrides.update(visual_ranker=None, text_ranker=None)
    else:
        model_class = _model_class(sam, torch)
        # Same ensemble as the released configs, but the Judge ranker uses our
        # configured Judge (official or mirror) instead of the hardcoded official repo.
        clap = settings.sam_audio_clap_checkpoint or None
        imagebind = settings.sam_audio_imagebind_checkpoint
        overrides["text_ranker"] = {
            "kind": "ensemble",
            "rankers": {
                "clap": [{"kind": "clap", "checkpoint": clap}, 5.0],
                "judge": [
                    {
                        "kind": "judge",
                        "checkpoint_or_model_id": settings.sam_audio_judge_model,
                    },
                    1.0,
                ],
            },
        }
        overrides["visual_ranker"] = (
            {"kind": "imagebind", "checkpoint": imagebind} if imagebind else None
        )
    if not settings.sam_audio_predict_spans:
        overrides["span_predictor"] = None
    model = model_class.from_pretrained(settings.sam_audio_model, **overrides)
    model = model.to(settings.sam_audio_device).eval()
    processor = sam.SAMAudioProcessor.from_pretrained(settings.sam_audio_model)
    return torch, model, processor


def _model_class(sam, torch):
    from .winner_decode import winner_decode_model

    return winner_decode_model(
        sam.SAMAudio, torch, import_module("sam_audio.model.model").SeparationResult
    )


def _ode_opt(settings: Settings) -> dict[str, object]:
    # SAM Audio's default is midpoint with step size 2/32, i.e. 16 steps.
    return {
        "method": "midpoint",
        "options": {"step_size": 1 / settings.sam_audio_ode_steps},
    }


def _infer(
    settings: Settings,
    audios: list[np.ndarray],
    descriptions: list[str],
    anchors: list[list[list[str | float]]] | None,
    attempt: int,
    *,
    video: Path | None = None,
    predict_spans: bool = False,
) -> list[np.ndarray]:
    torch, model, processor = _load()
    tf32 = settings.sam_audio_allow_tf32 and settings.sam_audio_device.startswith(
        "cuda"
    )
    previous_precision = torch.get_float32_matmul_precision() if tf32 else None
    if tf32:
        torch.set_float32_matmul_precision("high")
    try:
        batch = processor(
            descriptions=descriptions,
            audios=[torch.from_numpy(audio.T) for audio in audios],
            anchors=anchors if anchors and any(anchors) else None,
            **({"masked_videos": [str(video)]} if video is not None else {}),
        ).to(settings.sam_audio_device)
        with torch.inference_mode():
            torch.manual_seed(attempt)
            result = model.separate(
                batch,
                ode_opt=_ode_opt(settings),
                reranking_candidates=settings.sam_audio_reranking_candidates,
                predict_spans=predict_spans,
            )
        if len(result.target) != len(audios):
            raise RuntimeError("SAM Audio returned the wrong number of tracks")
        return [
            target.detach().cpu().float().numpy().reshape(-1, 1)
            for target in result.target
        ]
    finally:
        if previous_precision is not None:
            torch.set_float32_matmul_precision(previous_precision)


def _infer_full(
    settings: Settings,
    audio: np.ndarray,
    plans: list[SourcePlan],
    attempt: int,
    video: Path | None = None,
) -> list[np.ndarray]:
    """Whole mono for every plan, with its spans as anchors."""
    anchors = [[["+", span.start, span.end] for span in plan.spans] for plan in plans]
    return _infer(
        settings,
        [audio] * len(plans),
        [plan.description for plan in plans],
        anchors,
        attempt,
        video=video,
        predict_spans=settings.sam_audio_predict_spans,
    )


def _crop_windows(
    plan: SourcePlan, samples: int, padding: float
) -> list[tuple[int, int]]:
    """Sample ranges of the plan's spans widened by padding, merged where they overlap."""
    if not plan.spans:
        return [(0, samples)]
    windows: list[tuple[int, int]] = []
    for span in sorted(plan.spans, key=lambda span: span.start):
        start = max(0, round((span.start - padding) * 48000))
        end = min(samples, round((span.end + padding) * 48000))
        if start >= end:
            continue
        if windows and start <= windows[-1][1]:
            windows[-1] = windows[-1][0], max(end, windows[-1][1])
        else:
            windows.append((start, end))
    return windows


def _separate_crops(
    settings: Settings,
    audio: np.ndarray,
    plans: list[SourcePlan],
    attempt: int,
    padding: float,
) -> list[np.ndarray]:
    """Separate only the spans (text prompt, no anchors) and place them on a silent track.

    Crops are sorted by length and batched only with crops at least 75% as long, so a
    batch does not spend most of its compute on padding.
    """
    tracks = [np.zeros((len(audio), 1), dtype=np.float32) for _ in plans]
    crops = sorted(
        (
            (index, start, end)
            for index, plan in enumerate(plans)
            for start, end in _crop_windows(plan, len(audio), padding)
        ),
        key=lambda crop: crop[2] - crop[1],
    )
    if not crops:
        return tracks
    predict_for = [
        settings.sam_audio_predict_spans and not plan.spans for plan in plans
    ]
    torch, _, _ = _load()
    batch_size = settings.sam_audio_batch_size
    offset = 0
    while offset < len(crops):
        group = [crops[offset]]
        shortest = crops[offset][2] - crops[offset][1]
        predict_spans = predict_for[crops[offset][0]]
        for crop in crops[offset + 1 : offset + batch_size]:
            if predict_for[crop[0]] != predict_spans or shortest < 0.75 * (
                crop[2] - crop[1]
            ):
                break
            group.append(crop)
        try:
            targets = _infer(
                settings,
                [audio[start:end] for _, start, end in group],
                [plans[index].description for index, _, _ in group],
                None,
                attempt,
                predict_spans=predict_spans,
            )
        except torch.cuda.OutOfMemoryError:
            if len(group) == 1:
                raise
            batch_size = len(group) // 2
            # Release cached allocations after the failed frame has unwound.
            torch.cuda.empty_cache()
            continue
        for (index, start, end), target in zip(group, targets, strict=True):
            length = min(end - start, len(target))
            tracks[index][start : start + length] = target[:length]
        offset += len(group)
    return tracks


def _write_track(out: Path, target: np.ndarray, samples: int) -> Path:
    track = np.zeros((samples, 1), dtype=np.float32)
    length = min(samples, len(target))
    track[:length] = target[:length]
    return write_wav(out, track)


def separate_batch(
    mono: Path, plans: list[SourcePlan], outs: list[Path], attempt: int
) -> list[Path]:
    if not plans or len(plans) != len(outs):
        raise ValueError("expected one output path per source plan")
    settings = Settings()
    audio = read_wav(mono)
    padding = settings.sam_audio_crop_padding_s
    if padding is not None:
        with _model_lock:
            tracks = _separate_crops(settings, audio, plans, attempt, padding)
        return [
            _write_track(out, track, len(audio))
            for out, track in zip(outs, tracks, strict=True)
        ]
    jobs = list(zip(plans, outs, strict=True))
    # SAM Audio predicts spans only if the whole batch has no supplied anchors.
    groups = (
        [
            [job for job in jobs if bool(job[0].spans) == anchored]
            for anchored in (True, False)
        ]
        if settings.sam_audio_predict_spans
        else [jobs]
    )
    with _model_lock:
        torch, _, _ = _load()
        batch_size = settings.sam_audio_batch_size
        for group in groups:
            offset = 0
            while offset < len(group):
                batch = group[offset : offset + batch_size]
                try:
                    targets = _infer_full(
                        settings, audio, [plan for plan, _ in batch], attempt
                    )
                except torch.cuda.OutOfMemoryError:
                    if len(batch) == 1:
                        raise
                    batch_size = len(batch) // 2
                else:
                    for (_, out), target in zip(batch, targets, strict=True):
                        _write_track(out, target, len(audio))
                    offset += len(batch)
                    continue
                # Release cached allocations after the failed frame has unwound.
                torch.cuda.empty_cache()
    return outs


def separate(
    mono: Path, plan: SourcePlan, video: Path | None, out: Path, attempt: int
) -> Path:
    settings = Settings()
    audio = read_wav(mono)
    padding = settings.sam_audio_crop_padding_s
    with _model_lock:
        if video is None and padding is not None:
            target = _separate_crops(settings, audio, [plan], attempt, padding)[0]
        else:
            target = _infer_full(settings, audio, [plan], attempt, video)[0]
    return _write_track(out, target, len(audio))
