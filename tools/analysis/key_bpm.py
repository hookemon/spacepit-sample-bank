#!/usr/bin/env python3
"""Detect the musical KEY and TEMPO of an audio file — pure numpy, no librosa.

The ears behind thespacepit's in-Ableton "what key + bpm is this?" extension.
A Live extension can't analyse audio itself, so it hands a clip's WAV here.

  - KEY: chroma (folded magnitude spectrum) + Krumhansl-Schmuckler profile match.
         Reports a best guess + confidence + the runner-up (key detection from
         audio is a guess — honest about it).
  - TEMPO: spectral-flux onset novelty + autocorrelation over a sane BPM range.
         Returns None when the clip is too short / not rhythmic to call.

  python key_bpm.py path/to/loop.wav
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import soundfile as sf

PITCH_CLASSES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Krumhansl-Schmuckler key profiles (tonal hierarchy weights), one value per
# scale degree starting on the tonic. Industry-standard for key-finding.
KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def _to_mono(audio: np.ndarray) -> np.ndarray:
    return audio.mean(axis=1) if audio.ndim > 1 else audio


def _chroma(mono: np.ndarray, sr: int, fmin: float = 55.0, fmax: float = 2200.0) -> np.ndarray:
    """Fold the magnitude spectrum into 12 pitch classes (a chromagram summed over time).
    Uses a long FFT (≈3 Hz bins) so low notes land in the right pitch class — at 4096
    a semitone down low is narrower than a bin and smears into its neighbours."""
    n = 16384
    hop = 8192
    if len(mono) < n:
        mono = np.pad(mono, (0, n - len(mono)))
    win = np.hanning(n)
    freqs = np.fft.rfftfreq(n, 1.0 / sr)

    # Precompute the pitch class each FFT bin maps to (only within [fmin, fmax]).
    band = (freqs >= fmin) & (freqs <= fmax)
    bin_pc = np.full(freqs.shape, -1, dtype=int)
    f = freqs[band]
    midi = 69 + 12 * np.log2(f / 440.0)
    bin_pc[band] = np.round(midi).astype(int) % 12

    chroma = np.zeros(12)
    for start in range(0, len(mono) - n + 1, hop):
        frame = mono[start:start + n] * win
        mag = np.abs(np.fft.rfft(frame))
        mag = np.sqrt(mag)  # compress so a few loud partials don't dominate
        for pc in range(12):
            chroma[pc] += mag[bin_pc == pc].sum()
    s = chroma.sum()
    return chroma / s if s > 0 else chroma


def _bass_pc(mono: np.ndarray, sr: int, fmin: float = 40.0, fmax: float = 300.0) -> int:
    """Pitch class of the strongest BASS partial (40-300 Hz). For real loops the
    bassline almost always sits on the key's root, so it's a strong tonic cue.
    Uses a long FFT (≈3 Hz bins) because the main chroma's 11 Hz bins are too coarse
    to tell bass notes apart down low."""
    n = 16384
    if len(mono) < n:
        mono = np.pad(mono, (0, n - len(mono)))
    win = np.hanning(n)
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    band = (freqs >= fmin) & (freqs <= fmax)
    if not band.any():
        return -1
    # Average a handful of frames so a transient doesn't pick the note.
    acc = np.zeros(band.sum())
    hop = n // 2
    frames = 0
    for start in range(0, max(1, len(mono) - n + 1), hop):
        acc += np.abs(np.fft.rfft(mono[start:start + n] * win))[band]
        frames += 1
        if frames >= 8:
            break
    if acc.sum() <= 0:
        return -1
    peak_f = float(freqs[band][int(np.argmax(acc))])
    return int(round(69 + 12 * np.log2(peak_f / 440.0))) % 12


def _best_key(chroma: np.ndarray, bass_pc: int = -1):
    """Correlate the chroma against all 24 major/minor keys; return ranked matches.
    A modest bonus goes to keys whose tonic matches the bass root — enough to break
    the relative/parallel ambiguity that bare chords suffer, not enough to override
    a clearly stronger correlation."""
    c = chroma - chroma.mean()
    results = []
    for root in range(12):
        for mode, profile in (("major", KS_MAJOR), ("minor", KS_MINOR)):
            p = np.roll(profile, root)
            p = p - p.mean()
            denom = np.sqrt((c ** 2).sum() * (p ** 2).sum())
            corr = float((c * p).sum() / denom) if denom > 0 else 0.0
            score = corr + (0.12 if root == bass_pc else 0.0)
            results.append((score, corr, root, mode))
    results.sort(reverse=True)
    # Hand back (corr, root, mode) so confidence still reflects the real correlation.
    return [(corr, root, mode) for _score, corr, root, mode in results]


def _tempo(mono: np.ndarray, sr: int, bpm_min: float = 60.0, bpm_max: float = 200.0,
          min_conf: float = 0.15):
    """Spectral-flux novelty + autocorrelation. Returns (bpm, confidence) or (None, 0)
    when the material isn't rhythmic enough to call (a sustained pad, a one-shot)."""
    n = 1024
    hop = 512
    if len(mono) < sr * 1.5:  # under ~1.5s — nothing rhythmic to call
        return None, 0.0
    win = np.hanning(n)
    mags = []
    for start in range(0, len(mono) - n + 1, hop):
        mags.append(np.abs(np.fft.rfft(mono[start:start + n] * win)))
    mags = np.asarray(mags)
    if len(mags) < 8:
        return None, 0.0

    fps = sr / hop  # novelty frames per second

    # Onset novelty = sum of positive spectral change between frames.
    flux = np.maximum(0.0, np.diff(mags, axis=0)).sum(axis=1)
    # Detrend: subtract a ~1s moving average so a slow swell/pad doesn't read as pulse.
    w = max(1, int(fps))
    if w < len(flux):
        flux = np.maximum(0.0, flux - np.convolve(flux, np.ones(w) / w, mode="same"))
    if flux.sum() <= 0:
        return None, 0.0

    # Need several real onsets — a drone or one-shot has ~none.
    thr = flux.mean() + flux.std()
    peaks = (flux[1:-1] > thr) & (flux[1:-1] >= flux[:-2]) & (flux[1:-1] >= flux[2:])
    if int(peaks.sum()) < 4:
        return None, 0.0

    ac = np.correlate(flux, flux, mode="full")[len(flux) - 1:]
    if ac[0] <= 0:
        return None, 0.0
    ac = ac / ac[0]

    lag_min = int(round(fps * 60.0 / bpm_max))
    lag_max = min(int(round(fps * 60.0 / bpm_min)), len(ac) - 1)
    if lag_max <= lag_min:
        return None, 0.0

    lags = np.arange(lag_min, lag_max + 1)
    window = ac[lag_min:lag_max + 1]
    best = int(lags[np.argmax(window)])
    # Confidence = how far the best beat-lag peak stands above the baseline. A flat
    # autocorrelation (non-rhythmic) has no prominence → rejected.
    conf = float(np.max(window) - np.median(window))
    if conf < min_conf:
        return None, round(conf, 3)

    # Octave fix: beat-trackers love locking onto the HALF tempo of four-on-the-floor.
    # If the half-period lag (= double BPM) is nearly as strong, take the faster read.
    half = best // 2
    if half >= lag_min and ac[half] >= 0.65 * ac[best]:
        best = half
    bpm = 60.0 * fps / best

    # Fold any remaining octave error toward the musical sweet spot (70-180).
    while bpm < 70:
        bpm *= 2
    while bpm > 180:
        bpm /= 2
    return round(bpm, 1), round(conf, 3)


def analyze(wav_path: str) -> dict:
    audio, sr = sf.read(str(wav_path))
    mono = _to_mono(audio)
    dur = len(mono) / sr

    chroma = _chroma(mono, sr)
    ranked = _best_key(chroma, _bass_pc(mono, sr))
    top_corr, root, mode = ranked[0]
    _, alt_root, alt_mode = ranked[1]

    # Confidence: gap between #1 and #2 match, scaled to a friendly 0-1.
    gap = top_corr - ranked[1][0]
    confidence = float(np.clip(0.45 + gap * 2.2, 0.0, 0.99))

    bpm, bpm_conf = _tempo(mono, sr)

    return {
        "key": {
            "root": PITCH_CLASSES[root],
            "mode": mode,
            "name": f"{PITCH_CLASSES[root]} {mode}",
            "root_pc": root,
            "confidence": round(confidence, 2),
            "alt": f"{PITCH_CLASSES[alt_root]} {alt_mode}",
            "alt_pc": alt_root,
        },
        "bpm": bpm,
        "bpm_confidence": bpm_conf,
        "duration": round(dur, 2),
        "sr": sr,
    }


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: key_bpm.py <wav>"); sys.exit(1)
    wav = Path(sys.argv[1]).expanduser()
    if not wav.exists():
        print(f"not found: {wav}"); sys.exit(1)
    r = analyze(str(wav))
    k = r["key"]
    bpm = f'{r["bpm"]} BPM' if r["bpm"] else "no clear tempo"
    print(f"{wav.name}")
    print(f"  KEY:  {k['name']}  (conf {k['confidence']}, runner-up {k['alt']})")
    print(f"  BPM:  {bpm}  (conf {r['bpm_confidence']})")
    print(f"  {r['duration']}s @ {r['sr']}Hz")


if __name__ == "__main__":
    main()
