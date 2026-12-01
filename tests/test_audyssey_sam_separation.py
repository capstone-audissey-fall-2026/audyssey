import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

from audyssey.contracts import SourcePlan, Span
from audyssey.media import read_wav, write_wav
from audyssey.tools.separation import real
from tests.sam_audio_fakes import Tensor, fake_runtime

ODE2 = {'method': 'midpoint', 'options': {'step_size': 0.5}}


class SamSeparationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mono = write_wav(self.root / 'mono.wav', np.ones((100, 1)))
        self.plan = SourcePlan(name='voice', kind='dialogue', description='a voice')
        self.torch, self.sam, self.model, self.processor, self.batch = fake_runtime(
            'SAMAudio', 'SAMAudioProcessor'
        )
        self.model.separate.return_value = SimpleNamespace(target=[Tensor(np.full((1, 100), 0.5))])
        env = patch.dict(os.environ, {'AUDYSSEY_SAM_AUDIO_DEVICE': 'cpu'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        modules = patch.dict(sys.modules, torch=self.torch, sam_audio=self.sam)
        modules.start()
        self.addCleanup(modules.stop)
        winner_model = patch.object(real, '_model_class', return_value=self.sam.SAMAudio)
        self.winner_model = winner_model.start()
        self.addCleanup(winner_model.stop)
        if hasattr(real, '_load'):
            real._load.cache_clear()
            self.addCleanup(real._load.cache_clear)

    def separate(self, attempt=1, video=None):
        return real.separate(self.mono, self.plan, video, self.root / 'track.wav', attempt)

    def test_separate_passes_description_and_span_anchors(self):
        self.plan.spans = [Span(start=0, end=0.001), Span(start=0.001, end=0.002)]
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_CROP_PADDING_S=''):
            self.separate()
        args = self.processor.call_args.kwargs
        self.assertEqual(args['descriptions'], ['a voice'])
        self.assertEqual(args['anchors'], [[['+', 0.0, 0.001], ['+', 0.001, 0.002]]])
        self.assertNotIn('masked_videos', args)
        np.testing.assert_array_equal(args['audios'][0].data, np.ones((1, 100)))
        self.batch.to.assert_called_once_with('cpu')
        self.model.separate.assert_called_once_with(self.batch, ode_opt=ODE2, reranking_candidates=1, predict_spans=False)
        np.testing.assert_array_equal(read_wav(self.root / 'track.wav'), np.full((100, 1), 0.5))

    def test_separate_without_spans_uses_no_anchors(self):
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_PREDICT_SPANS='true', AUDYSSEY_SAM_AUDIO_RERANKING_CANDIDATES='3'):
            self.separate()
        self.assertIsNone(self.processor.call_args.kwargs['anchors'])
        self.model.separate.assert_called_once_with(self.batch, ode_opt=ODE2, reranking_candidates=3, predict_spans=True)

    def test_separate_writes_same_length_mono_48k(self):
        for length in (80, 120):
            with self.subTest(length=length):
                self.model.separate.return_value = SimpleNamespace(target=[Tensor(np.full((1, length), 0.5))])
                rate, data = wavfile.read(self.separate())
                self.assertEqual(rate, 48000)
                self.assertEqual(data.shape, (100,))
                self.assertEqual(read_wav(self.root / "track.wav").shape, (100, 1))
                self.assertEqual(data.dtype, np.float32)
                np.testing.assert_array_equal(data[:min(length, 100)], 0.5)
                if length < 100:
                    np.testing.assert_array_equal(data[length:], 0)

    def test_attempt_sets_seed(self):
        self.separate(1)
        self.separate(2)
        self.assertEqual([c.args[0] for c in self.torch.manual_seed.call_args_list], [1, 2])

    def test_model_loaded_once(self):
        self.separate()
        self.separate()
        self.sam.SAMAudio.from_pretrained.assert_called_once()
        self.sam.SAMAudioProcessor.from_pretrained.assert_called_once_with('facebook/sam-audio-large-tv')
        self.model.to.assert_called_once_with('cpu')
        self.model.eval.assert_called_once_with()

    def test_unused_rankers_and_span_predictor_never_built(self):
        # SAMAudio builds its rankers (incl. the official Judge) in __init__, so they
        # must be disabled through config overrides, not removed after loading.
        self.separate()
        self.sam.SAMAudio.from_pretrained.assert_called_once_with(
            'facebook/sam-audio-large-tv', visual_ranker=None, text_ranker=None, span_predictor=None
        )
        self.winner_model.assert_not_called()

    def test_reranking_builds_rankers_from_our_settings(self):
        # With several candidates SAMAudio needs its rankers; point the Judge ranker at our
        # configured Judge (official or mirror) instead of the hardcoded official repo.
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_PREDICT_SPANS='true', AUDYSSEY_SAM_AUDIO_RERANKING_CANDIDATES='3'):
            self.separate()
        self.winner_model.assert_called_once_with(self.sam, self.torch)
        self.sam.SAMAudio.from_pretrained.assert_called_once_with(
            'facebook/sam-audio-large-tv',
            text_ranker={'kind': 'ensemble', 'rankers': {
                'clap': [{'kind': 'clap', 'checkpoint': None}, 5.0],
                'judge': [{'kind': 'judge', 'checkpoint_or_model_id': 'facebook/sam-audio-judge'}, 1.0],
            }},
            visual_ranker=None,
        )

    def test_reranking_uses_configured_checkpoints(self):
        env = {
            'AUDYSSEY_SAM_AUDIO_RERANKING_CANDIDATES': '4',
            'AUDYSSEY_SAM_AUDIO_JUDGE_MODEL': 'mrfakename/sam-audio-judge',
            'AUDYSSEY_SAM_AUDIO_CLAP_CHECKPOINT': '/ckpt/630k-best.pt',
            'AUDYSSEY_SAM_AUDIO_IMAGEBIND_CHECKPOINT': '/ckpt/imagebind_huge.pth',
        }
        with patch.dict(os.environ, env):
            self.separate()
        kwargs = self.sam.SAMAudio.from_pretrained.call_args.kwargs
        self.assertEqual(kwargs['text_ranker']['rankers']['clap'][0]['checkpoint'], '/ckpt/630k-best.pt')
        self.assertEqual(kwargs['text_ranker']['rankers']['judge'][0]['checkpoint_or_model_id'], 'mrfakename/sam-audio-judge')
        self.assertEqual(kwargs['visual_ranker'], {'kind': 'imagebind', 'checkpoint': '/ckpt/imagebind_huge.pth'})
        self.assertIsNone(kwargs['span_predictor'])
        self.model.separate.assert_called_once_with(self.batch, ode_opt=ODE2, reranking_candidates=4, predict_spans=False)

    def test_missing_gpu_env_message(self):
        with patch.dict(sys.modules, torch=None, sam_audio=None):
            with self.assertRaisesRegex(RuntimeError, 'SAM Audio is not installed: install the gpu/ environment'):
                self.separate()

    def test_real_separate_passes_masked_video_only_when_given(self):
        from audyssey.contracts import VisualHint
        self.plan.visual_hint = VisualHint(time=0, box=(0, 0, .5, 1), description='a')
        self.separate()
        self.assertNotIn('masked_videos', self.processor.call_args.kwargs)
        self.separate(video=Path('unused.mp4'))
        self.assertEqual(self.processor.call_args.kwargs['masked_videos'], ['unused.mp4'])

    def test_source_batch_uses_entire_audio_and_preserves_anchors(self):
        self.plan.spans = [Span(start=0.0001, end=0.0005)]
        other = SourcePlan(name="wind", kind="ambience", description="rushing wind")
        outs = [self.root / "voice.wav", self.root / "wind.wav"]
        self.model.separate.return_value = SimpleNamespace(
            target=[Tensor(np.ones(100)), Tensor(np.full(100, 2))]
        )
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_BATCH_SIZE="2",
                        AUDYSSEY_SAM_AUDIO_CROP_PADDING_S=""):
            self.assertEqual(real.separate_batch(self.mono, [self.plan, other], outs, 1), outs)
        args = self.processor.call_args.kwargs
        self.assertEqual(args["descriptions"], ["a voice", "rushing wind"])
        self.assertEqual(args["anchors"], [[["+", 0.0001, 0.0005]], []])
        for audio in args["audios"]:
            np.testing.assert_array_equal(audio.data, np.ones((1, 100)))
        np.testing.assert_array_equal(read_wav(outs[0]), 1)
        np.testing.assert_array_equal(read_wav(outs[1]), 2)

    def test_explicit_anchors_do_not_disable_span_prediction_for_other_sources(self):
        self.plan.spans = [Span(start=0.0001, end=0.0005)]
        other = SourcePlan(name="wind", kind="ambience", description="rushing wind")
        self.model.separate.return_value = SimpleNamespace(target=[Tensor(np.ones(100))])
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_BATCH_SIZE="2",
                        AUDYSSEY_SAM_AUDIO_CROP_PADDING_S="",
                        AUDYSSEY_SAM_AUDIO_PREDICT_SPANS="true"):
            real.separate_batch(
                self.mono, [self.plan, other], [self.root / "a.wav", self.root / "b.wav"], 1
            )
        self.assertEqual([c.kwargs["anchors"] for c in self.processor.call_args_list],
                         [[[["+", 0.0001, 0.0005]]], None])
        self.assertTrue(all(c.kwargs["predict_spans"] for c in self.model.separate.call_args_list))

    def test_cuda_oom_keeps_lower_batch_size_and_restores_float32_precision(self):
        from unittest.mock import Mock

        class OutOfMemoryError(RuntimeError):
            pass

        self.torch.cuda = SimpleNamespace(OutOfMemoryError=OutOfMemoryError, empty_cache=Mock())
        self.torch.get_float32_matmul_precision = Mock(return_value="highest")
        self.torch.set_float32_matmul_precision = Mock()
        calls = []
        plans = [self.plan.model_copy(update={"description": str(i)}) for i in range(4)]
        outs = [self.root / f"{i}.wav" for i in range(len(plans))]

        def infer(*args, **kwargs):
            descriptions = self.processor.call_args.kwargs["descriptions"]
            calls.append(len(descriptions))
            if len(descriptions) > 1:
                raise OutOfMemoryError()
            return SimpleNamespace(target=[Tensor(np.full(100, int(s))) for s in descriptions])

        self.model.separate.side_effect = infer
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_BATCH_SIZE="2",
                        AUDYSSEY_SAM_AUDIO_CROP_PADDING_S="",
                        AUDYSSEY_SAM_AUDIO_DEVICE="cuda", AUDYSSEY_SAM_AUDIO_ALLOW_TF32="true"):
            real.separate_batch(self.mono, plans, outs, 1)
        self.assertEqual(calls, [2, 1, 1, 1, 1])
        self.torch.cuda.empty_cache.assert_called_once_with()
        precision_calls = self.torch.set_float32_matmul_precision.call_args_list
        self.assertEqual([c.args[0] for c in precision_calls], ["high", "highest"] * 5)
        for i, out in enumerate(outs):
            np.testing.assert_array_equal(read_wav(out), i)


class SamCropTests(unittest.TestCase):
    """Crop mode: only the padded spans go to SAM Audio, placed back on a silent track."""

    separate = SamSeparationTests.separate

    def setUp(self):
        SamSeparationTests.setUp(self)
        # One second whose sample values are their own index, so slices are checkable.
        self.mono = write_wav(self.root / 'mono.wav', np.arange(48000, dtype=np.float32).reshape(-1, 1) / 48000)

        def separate(batch, **kwargs):
            audios = self.processor.call_args.kwargs['audios']
            return SimpleNamespace(target=[Tensor(np.full(a.data.shape[-1], i + 1.0)) for i, a in enumerate(audios)])

        self.model.separate.side_effect = separate

    def test_default_ode_uses_two_steps_and_steps_are_configurable(self):
        self.separate()
        self.assertEqual(self.model.separate.call_args.kwargs['ode_opt'], ODE2)
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_ODE_STEPS='4'):
            self.separate()
        self.assertEqual(self.model.separate.call_args.kwargs['ode_opt']['options'], {'step_size': 0.25})

    def test_crop_sends_merged_padded_spans_without_anchors(self):
        self.plan.spans = [Span(start=0.2, end=0.3), Span(start=0.32, end=0.4)]
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_CROP_PADDING_S='0.05',
                        AUDYSSEY_SAM_AUDIO_PREDICT_SPANS='true'):
            track = read_wav(self.separate())
        args = self.processor.call_args.kwargs
        self.assertIsNone(args['anchors'])
        self.assertFalse(self.model.separate.call_args.kwargs['predict_spans'])
        # 0.15-0.35 and 0.27-0.45 overlap, so one crop 0.15-0.45 s.
        np.testing.assert_allclose(args['audios'][0].data[0], np.arange(7200, 21600) / 48000, atol=1e-6)
        self.assertEqual(track.shape, (48000, 1))
        np.testing.assert_array_equal(track[7200:21600], 1)
        self.assertEqual(np.count_nonzero(track), 14400)

    def test_crop_without_spans_uses_whole_audio(self):
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_CROP_PADDING_S='0.5'):
            track = read_wav(self.separate())
        self.assertEqual(self.processor.call_args.kwargs['audios'][0].data.shape[-1], 48000)
        np.testing.assert_array_equal(track, 1)

    def test_default_crop_adds_point_seven_seconds_of_context(self):
        self.plan.spans = [Span(start=0.8, end=0.9)]
        track = read_wav(self.separate())
        args = self.processor.call_args.kwargs
        self.assertIsNone(args['anchors'])
        np.testing.assert_array_equal(args['audios'][0].data[0], read_wav(self.mono)[4800:, 0])
        self.assertEqual(np.count_nonzero(track), 43200)

    def test_crop_batches_keep_unspanned_inputs_eligible_for_span_prediction(self):
        anchored = self.plan.model_copy(update={'spans': [Span(start=0.0, end=1.0)]})
        unspanned = self.plan.model_copy(update={'description': 'wind'})
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_PREDICT_SPANS='true'):
            real.separate_batch(self.mono, [anchored, unspanned], [self.root / 'a.wav', self.root / 'b.wav'], 1)
        self.assertEqual([call.kwargs['descriptions'] for call in self.processor.call_args_list], [['a voice'], ['wind']])
        self.assertEqual([call.kwargs['predict_spans'] for call in self.model.separate.call_args_list], [False, True])

    def test_visual_prompt_keeps_whole_audio_with_anchors(self):
        self.plan.spans = [Span(start=0.2, end=0.3)]
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_CROP_PADDING_S='0.5'):
            self.separate(video=self.root / 'masked.mp4')
        args = self.processor.call_args.kwargs
        self.assertEqual(args['anchors'], [[['+', 0.2, 0.3]]])
        self.assertEqual(args['audios'][0].data.shape[-1], 48000)

    def test_crop_batches_only_crops_of_similar_length(self):
        plans = [
            self.plan.model_copy(update={'description': 'long', 'spans': [Span(start=0.0, end=0.5)]}),
            self.plan.model_copy(update={'description': 'short', 'spans': [Span(start=0.6, end=0.7)]}),
            self.plan.model_copy(update={'description': 'near', 'spans': [Span(start=0.8, end=0.92)]}),
        ]
        outs = [self.root / f'{i}.wav' for i in range(3)]
        with patch.dict(os.environ, AUDYSSEY_SAM_AUDIO_CROP_PADDING_S='0'):
            self.assertEqual(real.separate_batch(self.mono, plans, outs, 1), outs)
        groups = [c.kwargs['descriptions'] for c in self.processor.call_args_list]
        # Sorted by length: 0.1 s and 0.12 s share a batch; 0.5 s is more than 4/3 longer.
        self.assertEqual(groups, [['short', 'near'], ['long']])
        tracks = [read_wav(out) for out in outs]
        np.testing.assert_array_equal(tracks[0][:24000], 1)
        np.testing.assert_array_equal(tracks[1][28800:33600], 1)
        np.testing.assert_array_equal(tracks[2][38400:44160], 2)
        self.assertEqual([np.count_nonzero(t) for t in tracks], [24000, 4800, 5760])
class WinnerDecodeTests(unittest.TestCase):
    def test_only_decodes_the_winning_residual_for_each_input(self):
        from unittest.mock import Mock

        from audyssey.tools.separation import winner_decode

        class Array(np.ndarray):
            device = "cpu"

            def transpose(self, first, second):
                return self.swapaxes(first, second)

            def argmax(self, dim):
                return super().argmax(axis=dim)

            def contiguous(self):
                return np.ascontiguousarray(self)

            def to(self, device):
                return self

        # Two input clips with eight candidates each. Each channel identifies
        # its candidate so the decoder's actual input can be checked.
        features = np.arange(32).reshape(16, 1, 2).view(Array)
        scores = np.zeros((2, 8)).view(Array)
        scores[0, 3] = scores[1, 6] = 1
        decode = Mock(side_effect=lambda rows: rows.reshape(len(rows), -1))
        solve = Mock(return_value=[features])
        torch = SimpleNamespace(
            randn_like=lambda audio: np.zeros_like(audio),
            tensor=lambda values, device: np.array(values),
            arange=lambda size, device: np.arange(size),
        )

        class Base:
            visual_ranker = None
            text_ranker = Mock(return_value=scores)
            audio_codec = SimpleNamespace(
                decode=decode, feature_idx_to_wav_idx=lambda sizes: sizes, sample_rate=48000
            )

            def _get_forward_args(self, batch, candidates):
                return {"audio_features": features}

            def unbatch(self, rows, sizes):
                return [row[..., :size] for row, size in zip(rows, sizes, strict=True)]

        batch = SimpleNamespace(
            sizes=[1, 1], audios=[np.zeros((1, 1))] * 2,
            descriptions=["voice", "wind"], masked_video=None
        )
        # The ranker input uses Tensor.expand, which is equivalent to broadcasting.
        class Audio(Array):
            def expand(self, rows, length):
                return np.broadcast_to(self, (rows, self.shape[1]))

        batch.audios = [audio.view(Audio) for audio in batch.audios]
        with patch.object(winner_decode, "import_module", return_value=SimpleNamespace(odeint=solve)):
            model = winner_decode.winner_decode_model(Base, torch, SimpleNamespace)()
        result = model.separate(batch, ode_opt={}, reranking_candidates=8)
        self.assertEqual([len(call.args[0]) for call in decode.call_args_list], [16, 2])
        np.testing.assert_array_equal(decode.call_args_list[1].args[0].ravel(), [7, 29])
        np.testing.assert_array_equal(np.ravel(result.target), [6, 28])
        np.testing.assert_array_equal(np.ravel(result.residual), [7, 29])
