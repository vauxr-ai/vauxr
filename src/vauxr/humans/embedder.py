"""In-process CPU-only ONNX human voiceprint embedder (WeSpeaker ResNet34-LM).

Extracts 80-dim log-mel filterbank features in pure NumPy and runs inference
via onnxruntime on CPU. Model weights (~25 MB) are cached under
`<VAUXR_DATA_DIR>/models/` (overridable via `VAUXR_MODELS_DIR`) and are
never committed to git. Gracefully degrades when the model or runtime is
unavailable.
"""

from __future__ import annotations

import io
import logging
import math
import os
import tempfile
import threading
import urllib.request
import wave
from pathlib import Path
from typing import Any, Protocol

from vauxr.config import get_config

log = logging.getLogger("vauxr.humans.embedder")

DEFAULT_MODEL_FILENAME = "wespeaker_en_voxceleb_resnet34_LM.onnx"
DEFAULT_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
)
TARGET_SAMPLE_RATE = 16000
MAX_AUDIO_SECONDS = 15.0
MIN_EMBED_SECONDS = 0.25


class HumanEmbedder(Protocol):
    """Protocol for in-process human voiceprint embedding extractors."""

    def is_ready(self) -> bool: ...

    def embed_pcm16(self, pcm16: bytes, sample_rate: int = TARGET_SAMPLE_RATE) -> list[float] | None: ...


def models_dir() -> Path:
    override = os.environ.get("VAUXR_MODELS_DIR", "").strip()
    if override:
        return Path(override)
    return Path(get_config().data_dir) / "models"


def model_path() -> Path:
    return models_dir() / DEFAULT_MODEL_FILENAME


def auto_download_enabled() -> bool:
    raw = os.environ.get("VAUXR_SPEAKER_AUTO_DOWNLOAD", "1").strip().lower()
    return raw not in ("0", "false", "no")


def decode_audio_to_pcm16(data: bytes, default_sample_rate: int = TARGET_SAMPLE_RATE) -> tuple[bytes, int]:
    """Decode WAV or raw PCM16 mono bytes into 16kHz mono 16-bit little-endian PCM."""
    if not data:
        raise ValueError("Empty audio sample")

    sample_rate = default_sample_rate
    pcm_bytes = data
    channels = 1

    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(data), "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                sample_rate = wf.getframerate()
                if sampwidth != 2:
                    raise ValueError("Only 16-bit PCM WAV audio is supported")
                if channels not in (1, 2):
                    raise ValueError("Only mono or stereo WAV audio is supported")
                if sample_rate < 8000 or sample_rate > 96000:
                    raise ValueError("Unsupported WAV sample rate")
                pcm_bytes = wf.readframes(wf.getnframes())
        except wave.Error as err:
            raise ValueError("Invalid WAV audio") from err
    else:
        if len(pcm_bytes) % 2 != 0:
            pcm_bytes = pcm_bytes[:-1]

    if not pcm_bytes:
        raise ValueError("Audio sample contains no frames")

    try:
        import numpy as np
    except ImportError as err:
        raise RuntimeError("NumPy is required for audio processing") from err

    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    if channels == 2:
        if len(samples) % 2 != 0:
            samples = samples[:-1]
        samples = samples.reshape(-1, 2).mean(axis=1)

    if sample_rate != TARGET_SAMPLE_RATE and len(samples) > 1:
        duration = len(samples) / float(sample_rate)
        target_len = max(1, int(round(duration * TARGET_SAMPLE_RATE)))
        x_old = np.linspace(0.0, 1.0, num=len(samples), dtype=np.float32)
        x_new = np.linspace(0.0, 1.0, num=target_len, dtype=np.float32)
        samples = np.interp(x_new, x_old, samples).astype(np.float32)
        sample_rate = TARGET_SAMPLE_RATE

    max_samples = int(MAX_AUDIO_SECONDS * TARGET_SAMPLE_RATE)
    if len(samples) > max_samples:
        samples = samples[:max_samples]

    out = np.clip(np.rint(samples), -32768, 32767).astype(np.int16).tobytes()
    return out, sample_rate


def pcm16_duration_seconds(pcm16: bytes, sample_rate: int = TARGET_SAMPLE_RATE) -> float:
    if sample_rate <= 0 or not pcm16:
        return 0.0
    return (len(pcm16) // 2) / float(sample_rate)


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * math.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def _mel_filterbank(
    sample_rate: int = TARGET_SAMPLE_RATE,
    n_fft: int = 512,
    n_mels: int = 80,
    f_min: float = 20.0,
    f_max: float = 0.0,
) -> Any:
    """Kaldi-compatible triangular mel filterbank evaluated in the HTK mel domain."""
    import numpy as np

    nyquist = sample_rate / 2.0
    high_freq = nyquist if f_max <= 0.0 else min(f_max, nyquist)
    n_freqs = n_fft // 2 + 1
    mel_min = _hz_to_mel(f_min)
    mel_max = _hz_to_mel(high_freq)
    mel_points = np.linspace(mel_min, mel_max, n_mels + 2, dtype=np.float64)

    bin_freqs = np.arange(n_freqs, dtype=np.float64) * (sample_rate / float(n_fft))
    bin_mels = 2595.0 * np.log10(1.0 + bin_freqs / 700.0)

    fb = np.zeros((n_mels, n_freqs), dtype=np.float32)
    for m in range(n_mels):
        left_mel, center_mel, right_mel = mel_points[m], mel_points[m + 1], mel_points[m + 2]
        up = (bin_mels - left_mel) / max(center_mel - left_mel, 1e-12)
        down = (right_mel - bin_mels) / max(right_mel - center_mel, 1e-12)
        fb[m] = np.maximum(0.0, np.minimum(up, down)).astype(np.float32)
    return fb


_FBANK_CACHE: dict[tuple[int, int, int], Any] = {}
_POVEY_WINDOW_CACHE: dict[int, Any] = {}


def _povey_window(frame_len: int) -> Any:
    """Kaldi Povey window: hann(N)^0.85."""
    import numpy as np

    win = _POVEY_WINDOW_CACHE.get(frame_len)
    if win is None:
        n = np.arange(frame_len, dtype=np.float64)
        hann = 0.5 - 0.5 * np.cos(2.0 * np.pi * n / float(frame_len - 1))
        win = np.power(hann, 0.85).astype(np.float32)
        _POVEY_WINDOW_CACHE[frame_len] = win
    return win


def extract_fbank(pcm16: bytes, sample_rate: int = TARGET_SAMPLE_RATE, n_mels: int = 80) -> Any:
    """Compute Kaldi/WeSpeaker-compatible 80-dim log-mel filterbank features (T, 80).

    Matches Kaldi `fbank` / `kaldi-native-fbank` defaults used by WeSpeaker ONNX:
    16-bit PCM amplitude scale, `snip_edges=True`, `dither=0.0`, per-frame DC offset
    removal, per-frame pre-emphasis (0.97), Povey window, 512-pt FFT power spectrum,
    80 HTK mel bins from 20 Hz to Nyquist, log with float32 epsilon floor, and
    per-utterance CMVN.
    """
    import numpy as np

    if sample_rate != TARGET_SAMPLE_RATE:
        pcm16, sample_rate = decode_audio_to_pcm16(pcm16, default_sample_rate=sample_rate)

    # Kaldi fbank expects 16-bit PCM amplitude scale (-32768..32767)
    wav = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
    frame_len = 400  # 25 ms @ 16 kHz
    frame_hop = 160  # 10 ms @ 16 kHz
    n_fft = 512

    if len(wav) < frame_len:
        raise ValueError("Audio too short for speaker embedding")

    # snip_edges=True
    num_frames = 1 + (len(wav) - frame_len) // frame_hop
    if num_frames < 1:
        raise ValueError("Audio too short for speaker embedding")

    indices = (
        np.arange(frame_len, dtype=np.int64)[None, :]
        + np.arange(num_frames, dtype=np.int64)[:, None] * frame_hop
    )
    frames = wav[indices].copy()

    # 1. Remove per-frame DC offset (Kaldi remove_dc_offset=True)
    frames -= frames.mean(axis=1, keepdims=True)

    # 2. Per-frame pre-emphasis (0.97) matching Kaldi ProcessWindow
    preemph = np.empty_like(frames)
    preemph[:, 0] = frames[:, 0] * (1.0 - 0.97)
    preemph[:, 1:] = frames[:, 1:] - 0.97 * frames[:, :-1]

    # 3. Povey window (hann^0.85)
    preemph *= _povey_window(frame_len)[None, :]

    # 4. 512-pt RFFT power spectrum
    spec = np.fft.rfft(preemph, n=n_fft, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)

    cache_key = (sample_rate, n_fft, n_mels)
    fb = _FBANK_CACHE.get(cache_key)
    if fb is None:
        fb = _mel_filterbank(sample_rate=sample_rate, n_fft=n_fft, n_mels=n_mels)
        _FBANK_CACHE[cache_key] = fb

    mel_energies = np.matmul(power, fb.T)
    eps = float(np.finfo(np.float32).eps)
    log_mel = np.log(np.maximum(mel_energies, eps)).astype(np.float32)

    # 5. Per-utterance CMVN expected by WeSpeaker ONNX models
    log_mel -= log_mel.mean(axis=0, keepdims=True)
    return log_mel


class OnnxHumanEmbedder:
    """Thread-safe lazy-loading ONNX human voiceprint embedder."""

    def __init__(self, weights_path: Path | None = None, model_url: str | None = None) -> None:
        self._explicit_path = weights_path
        self._model_url = model_url
        self._lock = threading.Lock()
        self._session: Any = None
        self._input_name: str = ""
        self._loaded_path: Path | None = None
        self._download_failed = False

    def weights_path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else model_path()

    def is_ready(self) -> bool:
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
        except ImportError:
            return False
        return self.weights_path().is_file()

    def ensure_downloaded(self) -> bool:
        target = self.weights_path()
        if target.is_file():
            return True
        if not auto_download_enabled():
            return False
        with self._lock:
            if target.is_file():
                return True
            if self._download_failed:
                return False
            url = (
                self._model_url
                or os.environ.get("VAUXR_SPEAKER_MODEL_URL", "").strip()
                or DEFAULT_MODEL_URL
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_name: str | None = None
            try:
                log.info("Downloading speaker embedding model to %s", target)
                req = urllib.request.Request(url, headers={"User-Agent": "vauxr-speaker-id/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                    fd, tmp_name = tempfile.mkstemp(prefix=".speaker-model-", dir=target.parent)
                    with os.fdopen(fd, "wb") as out:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            out.write(chunk)
                        out.flush()
                        os.fsync(out.fileno())
                os.replace(tmp_name, target)
                tmp_name = None
                log.info("Speaker embedding model downloaded (%d bytes)", target.stat().st_size)
                return True
            except Exception as err:  # noqa: BLE001
                self._download_failed = True
                log.warning("Speaker embedding model download unavailable: %s", err)
                return False
            finally:
                if tmp_name and os.path.exists(tmp_name):
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass

    def _get_session(self) -> tuple[Any, str] | None:
        target = self.weights_path()
        with self._lock:
            if self._session is not None and self._loaded_path == target:
                return self._session, self._input_name
            if not target.is_file():
                return None
            try:
                import onnxruntime as ort
            except ImportError:
                log.warning("onnxruntime not installed; speaker identification disabled")
                return None
            try:
                opts = ort.SessionOptions()
                opts.inter_op_num_threads = 1
                opts.intra_op_num_threads = 2
                session = ort.InferenceSession(
                    str(target), sess_options=opts, providers=["CPUExecutionProvider"]
                )
                input_name = session.get_inputs()[0].name
                self._session = session
                self._input_name = input_name
                self._loaded_path = target
                return session, input_name
            except Exception as err:  # noqa: BLE001
                log.warning("Failed to load speaker embedding ONNX model: %s", err)
                return None

    def embed_pcm16(
        self,
        pcm16: bytes,
        sample_rate: int = TARGET_SAMPLE_RATE,
        *,
        allow_download: bool = False,
    ) -> list[float] | None:
        if pcm16_duration_seconds(pcm16, sample_rate) < MIN_EMBED_SECONDS:
            return None
        if not self.weights_path().is_file():
            if not allow_download or not self.ensure_downloaded():
                return None
        loaded = self._get_session()
        if loaded is None:
            return None
        session, input_name = loaded
        try:
            import numpy as np

            feats = extract_fbank(pcm16, sample_rate=sample_rate)
            inp = np.expand_dims(feats, axis=0).astype(np.float32)
            outputs = session.run(None, {input_name: inp})
            emb = np.asarray(outputs[0], dtype=np.float32).reshape(-1)
            norm = float(np.linalg.norm(emb))
            if norm <= 0.0 or not math.isfinite(norm):
                return None
            emb = emb / norm
            return [float(x) for x in emb.tolist()]
        except Exception as err:  # noqa: BLE001
            log.warning("Speaker embedding inference failed: %s", err)
            return None


_default_embedder: HumanEmbedder | None = None


def get_embedder() -> HumanEmbedder:
    global _default_embedder
    if _default_embedder is None:
        _default_embedder = OnnxHumanEmbedder()
    return _default_embedder


def set_embedder(embedder: HumanEmbedder | None) -> None:
    """Override the process-wide embedder (primarily for tests)."""
    global _default_embedder
    _default_embedder = embedder
