"""GigaAM Multilingual-v2 RNN-T ONNX (INT4 encoder) offline ASR wrapper.

Inference logic from the published client of the ai-babai/gigaam-multilingual-v2-onnx
package (MIT), tuned for latency:
- thread pool spinning off: measured 0.87 s vs 1.03 s with spinning (5 s clip,
  12 threads) and no busy-wait burning every core during/after each decode.
- no arena shrinkage between runs: re-allocating ~1 GB per utterance was the
  single largest per-call cost.
- prepacking: ORT would otherwise duplicate the INT4 encoder as packed fp32
  (~+430 MB RSS), but decoding gets ~4x faster.
"""
import json
import os
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "2")

import numpy as np
import onnxruntime as ort
import sentencepiece as spm


class GigaAM:
    def __init__(self, package, cpu_threads=2):
        package = Path(package)
        manifest = json.loads((package / "manifest.json").read_text())
        config = json.loads((package / "config.json").read_text())["cfg"]
        prefix = manifest["model_name"]
        self.preprocessor = config["preprocessor"]
        language = config["language_conditioning"]
        self.slots = {code: i for i, code in enumerate(["auto", *language["languages"]])}
        self.num_slots = language["num_slots"]
        with np.load(package / f"{prefix}_mel.npz") as mel:
            self.window = mel["window"]
            self.filterbank = mel["filterbank"]
        # only the e2e (formatted) head is used; raw tokenizer not loaded
        self.tokenizer = spm.SentencePieceProcessor(
            model_file=str(package / f"{prefix}_e2e_tokenizer.model"))
        encoder_file = manifest.get("encoder_filename") or next(
            name for name in manifest["files"] if "encoder" in name and name.endswith(".onnx"))
        self.encoder = self._session(package / encoder_file, cpu_threads)
        self.advance = self._session(package / f"{prefix}_advance.onnx", cpu_threads)
        self.encoder_inputs = [n.name for n in self.encoder.get_inputs()]
        self.features_dtype = (np.float16 if self.encoder.get_inputs()[0].type == "tensor(float16)"
                               else np.float32)
        self.language_dtype = (np.float16 if self.encoder.get_inputs()[2].type == "tensor(float16)"
                               else np.float32)
        self._lang_vecs = {}

    @staticmethod
    def _session(path, threads):
        o = ort.SessionOptions()
        o.intra_op_num_threads = int(threads)
        o.inter_op_num_threads = 1
        o.add_session_config_entry("session.intra_op.allow_spinning", "0")
        # prepacking: +~430 MB RSS, ~4x faster decode (latency target 2-3 s after wake)
        o.add_session_config_entry("session.disable_prepacking", "0")
        o.add_session_config_entry("session.set_denormal_as_zero", "1")
        o.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        s = ort.InferenceSession(str(path), sess_options=o, providers=["CPUExecutionProvider"])
        s.disable_fallback()
        return s

    def features(self, audio):
        length = self.preprocessor["win_length"]
        if audio.size < length:
            raise ValueError("audio shorter than one frame")
        frames = np.lib.stride_tricks.sliding_window_view(audio, length)[:: self.preprocessor["hop_length"]]
        spectrum = np.fft.rfft(frames * self.window, n=self.preprocessor["n_fft"])
        power = spectrum.real**2 + spectrum.imag**2
        mel = np.log(np.clip(power @ self.filterbank, 1e-9, 1e9))
        return mel.T[None, :, :]

    def transcribe(self, audio, language="ro"):
        """audio: float32 16 kHz mono ndarray, up to 30 s. Returns formatted text."""
        features = self.features(audio).astype(self.features_dtype, copy=False)
        lv = self._lang_vecs.get(language)
        if lv is None:
            lv = np.zeros((1, self.num_slots), dtype=self.language_dtype)
            lv[0, self.slots[language]] = 1
            self._lang_vecs[language] = lv
        sizes = np.array([features.shape[-1]], dtype=np.int64)
        lengths, projected = self.encoder.run(
            None, dict(zip(self.encoder_inputs, (features, sizes, lv), strict=True)))
        (tokens,) = self.advance.run(None, {"projected": projected, "lengths": lengths})
        row = tokens.transpose(1, 2, 0)[0, 0, :]
        return self.tokenizer.decode(row[row >= 0].tolist())
