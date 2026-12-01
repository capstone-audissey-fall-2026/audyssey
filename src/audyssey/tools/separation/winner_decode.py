# Adapted from Meta SAM Audio (bb4c699) under the accompanying SAM-LICENSE.txt.
from importlib import import_module
from typing import Any


def winner_decode_model(base: Any, torch: Any, separation_result: Any) -> Any:
    odeint = import_module("torchdiffeq").odeint

    # Adapt SAM Audio bb4c699's separation path. Its rankers only use target audio.
    class WinnerDecodeSAMAudio(base):
        def separate(
            self,
            batch,
            *,
            ode_opt,
            reranking_candidates: int = 1,
            predict_spans: bool = False,
        ):
            # Encode audio
            forward_args = self._get_forward_args(
                batch, candidates=reranking_candidates
            )

            if (
                predict_spans
                and hasattr(self, "span_predictor")
                and batch.anchors is None
            ):
                batch = self.predict_spans(
                    batch=batch,
                    audio_features=self._unrepeat_from_reranking(
                        forward_args["audio_features"], reranking_candidates
                    ),
                    audio_pad_mask=self._unrepeat_from_reranking(
                        forward_args["audio_pad_mask"], reranking_candidates
                    ),
                )

                # Refresh anchor conditioning created by predict_spans()
                forward_args.update(
                    {
                        "anchor_ids": self._repeat_for_reranking(
                            batch.anchor_ids, reranking_candidates
                        ),
                        "anchor_alignment": self._repeat_for_reranking(
                            batch.anchor_alignment, reranking_candidates
                        ),
                    }
                )

            audio_features = forward_args["audio_features"]
            B, T, C = audio_features.shape
            C = C // 2  # we stack audio_features, so the actual channels is half

            noise = torch.randn_like(audio_features)

            def vector_field(t, noisy_audio):
                res = self.forward(
                    noisy_audio=noisy_audio,
                    time=t.expand(noisy_audio.size(0)),
                    **forward_args,
                )
                return res

            states = odeint(
                vector_field,
                noise,
                torch.tensor([0.0, 1.0], device=noise.device),
                **ode_opt,
            )
            features = states[-1].transpose(1, 2).reshape(B, 2, C, T)
            batch_size = B // reranking_candidates
            sizes = self.audio_codec.feature_idx_to_wav_idx(batch.sizes)
            target_wavs = self.unbatch(
                self.audio_codec.decode(features[:, 0].contiguous()).reshape(
                    batch_size, reranking_candidates, -1
                ),
                sizes,
            )

            if (
                reranking_candidates > 1
                and batch.masked_video is not None
                and self.visual_ranker is not None
            ):
                scores = self.visual_ranker(
                    extracted_audio=target_wavs,
                    videos=batch.masked_video,
                    sample_rate=self.audio_codec.sample_rate,
                )
                idxs = scores.argmax(dim=1)
            elif reranking_candidates > 1 and self.text_ranker is not None:
                input_audio = [
                    audio[:, :size].expand(reranking_candidates, -1)
                    for audio, size in zip(batch.audios, sizes, strict=False)
                ]
                scores = self.text_ranker(
                    extracted_audio=target_wavs,
                    input_audio=input_audio,
                    descriptions=batch.descriptions,
                    sample_rate=self.audio_codec.sample_rate,
                )
                idxs = scores.argmax(dim=1)
            else:
                idxs = torch.zeros(batch_size, dtype=torch.long, device=noise.device)

            winners = torch.arange(
                batch_size, device=noise.device
            ) * reranking_candidates + idxs.to(noise.device)
            residual_wavs = self.audio_codec.decode(features[winners, 1]).reshape(
                batch_size, -1
            )
            return separation_result(
                target=[wav[idx] for wav, idx in zip(target_wavs, idxs, strict=True)],
                residual=self.unbatch(residual_wavs, sizes),
                noise=noise,
            )

    return WinnerDecodeSAMAudio
