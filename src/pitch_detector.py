"""
Real-time pitch detection for violin.

PitchDetector  – stateless; call detect(frame) → Hz
AudioStream    – wraps sounddevice; calls a callback with (freq_hz, rms) on
                 every analysis hop (~12 ms at default settings).

Algorithm: YIN with FFT-based autocorrelation (de Cheveigné & Kawahara 2002).
Works reliably across the full violin range G3 (196 Hz) → A7 (3520 Hz).
"""

import numpy as np
import threading
from typing import Callable, Optional

SAMPLE_RATE   = 44100
FRAME_SIZE    = 2048   # ~46 ms  — enough periods even for low G3
HOP_SIZE      = 512    # ~12 ms  — analysis cadence
SILENCE_RMS   = 0.015  # frames quieter than this are treated as silence
MIN_FREQ      = 170    # Hz — below violin's lowest practical note (G3=196)
MAX_FREQ      = 3600   # Hz — above violin's highest practical note


class PitchDetector:
    """Stateless YIN pitch estimator."""

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        min_freq: float = MIN_FREQ,
        max_freq: float = MAX_FREQ,
    ):
        self.sample_rate = sample_rate
        self._min_tau = max(2, int(sample_rate / max_freq))
        self._max_tau = int(sample_rate / min_freq) + 1

    def detect(self, frame: np.ndarray, threshold: float = 0.12) -> float:
        """
        Estimate fundamental frequency from a mono audio frame.

        Returns frequency in Hz, or 0.0 for silence / unvoiced frames.
        """
        frame = np.asarray(frame, dtype=np.float64)
        N = len(frame)
        max_tau = min(self._max_tau, N // 2)

        if max_tau <= self._min_tau:
            return 0.0

        rms = float(np.sqrt(np.mean(frame ** 2)))
        if rms < SILENCE_RMS:
            return 0.0

        # ── Step 1 & 2: difference function via FFT autocorrelation ─────────
        # d(τ) ≈ 2·(r[0] − r[τ])  where r = circular autocorrelation
        fft  = np.fft.rfft(frame, n=2 * N)
        acf  = np.fft.irfft(fft * fft.conj())[:max_tau].real

        diff    = np.empty(max_tau)
        diff[0] = 0.0
        if max_tau > 1:
            diff[1:] = 2.0 * (acf[0] - acf[1:max_tau])
        diff = np.maximum(diff, 0.0)   # numerical safety

        # ── Step 3: cumulative mean normalised difference (CMNDF) ────────────
        cmndf    = np.ones(max_tau)
        cmndf[0] = 1.0
        if max_tau > 1:
            cumsum = np.cumsum(diff[1:max_tau])
            taus   = np.arange(1, max_tau, dtype=np.float64)
            with np.errstate(divide='ignore', invalid='ignore'):
                cmndf[1:] = np.where(
                    cumsum > 0,
                    diff[1:max_tau] * taus / cumsum,
                    1.0,
                )

        # ── Step 4: find the first dip below threshold ───────────────────────
        search = cmndf[self._min_tau:max_tau]
        below  = np.where(search < threshold)[0]

        if len(below) == 0:
            best = int(np.argmin(search))
            if search[best] > 0.35:
                return 0.0          # no credible pitch
            tau_est = best + self._min_tau
        else:
            tau_est = int(below[0]) + self._min_tau
            # walk to the local minimum
            while tau_est + 1 < max_tau and cmndf[tau_est + 1] < cmndf[tau_est]:
                tau_est += 1

        # ── Step 5: parabolic interpolation for sub-sample accuracy ──────────
        if self._min_tau < tau_est < max_tau - 1:
            s0, s1, s2 = cmndf[tau_est - 1], cmndf[tau_est], cmndf[tau_est + 1]
            denom = 2.0 * s1 - s2 - s0
            tau_f = (tau_est + (s2 - s0) / (2.0 * denom)
                     if abs(denom) > 1e-12 else float(tau_est))
        else:
            tau_f = float(tau_est)

        if tau_f <= 0:
            return 0.0

        freq = self.sample_rate / tau_f
        return float(freq) if MIN_FREQ <= freq <= MAX_FREQ else 0.0


# ── Audio stream ─────────────────────────────────────────────────────────────

class AudioStream:
    """
    Opens the default microphone via sounddevice and emits (freq_hz, rms)
    pairs to a callback every HOP_SIZE samples (~12 ms).

    The callback is invoked from the audio thread — keep it fast (just
    put data into a queue).
    """

    def __init__(
        self,
        on_frame: Callable[[float, float], None],
        sample_rate: int = SAMPLE_RATE,
        frame_size: int = FRAME_SIZE,
        hop_size: int = HOP_SIZE,
        device: Optional[int] = None,
    ):
        self._on_frame   = on_frame
        self._sample_rate = sample_rate
        self._frame_size  = frame_size
        self._hop_size    = hop_size
        self._device      = device
        self._detector    = PitchDetector(sample_rate)
        self._buffer      = np.zeros(frame_size, dtype=np.float32)
        self._buf_ptr     = 0          # how many new samples in current hop
        self._stream      = None
        self._lock        = threading.Lock()

    # ── public ───────────────────────────────────────────────────────────────

    def start(self):
        import sounddevice as sd
        self._stream = sd.InputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype='float32',
            blocksize=self._hop_size,
            device=self._device,
            callback=self._callback,
            latency='low',
        )
        self._stream.start()

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    @staticmethod
    def list_devices() -> str:
        """Return a human-readable device list (for debug/settings)."""
        try:
            import sounddevice as sd
            return str(sd.query_devices())
        except Exception as e:
            return f"(could not query devices: {e})"

    # ── internal ─────────────────────────────────────────────────────────────

    def _callback(self, indata, frames, time_info, status):
        mono = indata[:, 0]
        with self._lock:
            # Shift rolling buffer and fill in new samples
            shift = min(frames, self._frame_size)
            self._buffer[:-shift] = self._buffer[shift:]
            self._buffer[-shift:] = mono[-shift:]

        rms  = float(np.sqrt(np.mean(mono ** 2)))
        freq = self._detector.detect(self._buffer.copy())
        self._on_frame(freq, rms)
