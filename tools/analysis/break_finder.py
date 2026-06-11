#!/usr/bin/env python3
"""Find the BREAKS in a record — the sections where the drums are exposed — pure numpy.

The sample-digger's dream as an Ableton right-click: drop a 3-minute soul record in,
and this points at the spots worth looping (drums out front, band dropped back) and can
chop each one into its own WAV.

How it hears a break (no librosa):
  - HPSS-lite: split the spectrogram into a HARMONIC part (sustained, time-smooth ridges
    = pads/keys/vocals) and a PERCUSSIVE part (broadband transients = drum hits).
  - drum-exposure score per window = percussive energy / total energy. High when the
    band drops out and the drums carry it; low under a sustained melodic mix.
  - gate on real rhythm (onset rate) + enough level (not silence).
Then merge hot windows into regions, rank them, and read each region's tempo.

  python break_finder.py record.wav
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import soundfile as sf

N_FFT = 2048
HOP = 512


def _to_mono(audio: np.ndarray) -> np.ndarray:
    return audio.mean(axis=1) if audio.ndim > 1 else audio


def _spectrogram(mono: np.ndarray):
    win = np.hanning(N_FFT)
    frames = range(0, max(1, len(mono) - N_FFT + 1), HOP)
    S = np.asarray([np.abs(np.fft.rfft(mono[s:s + N_FFT] * win)) for s in frames])
    return S  # (n_frames, n_bins)


def _moving_avg(x: np.ndarray, w: int, axis: int) -> np.ndarray:
    """Centered moving average along an axis (cheap HPSS smoother)."""
    if w < 2:
        return x
    k = np.ones(w) / w
    return np.apply_along_axis(lambda m: np.convolve(m, k, mode="same"), axis, x)


def _frame_features(mono: np.ndarray, sr: int):
    """Per-frame: drum-exposure score, percussive energy, total energy. Frame rate = sr/HOP."""
    S = _spectrogram(mono)
    if S.shape[0] < 4:
        return None
    fps = sr / HOP
    # Harmonic = sustained content (smooth across ~0.4s of time, per bin).
    h_win = max(2, int(0.4 * fps))
    H = _moving_avg(S, h_win, axis=0)
    # Percussive = the transient residual above the sustained floor.
    P = np.maximum(0.0, S - H)
    s_e = S.sum(axis=1) + 1e-9
    p_e = P.sum(axis=1)
    drum = p_e / s_e                      # 0..1, high = drums exposed
    return {"drum": drum, "p_e": p_e, "s_e": s_e, "fps": fps, "S": S}


def find_breaks(mono: np.ndarray, sr: int, top_n: int = 4,
                min_len_s: float = 1.5, score_gate: float = 0.62):
    feats = _frame_features(mono, sr)
    if feats is None:
        return []
    drum, p_e, s_e, fps, S = feats["drum"], feats["p_e"], feats["s_e"], feats["fps"], feats["S"]

    # Aggregate frames into ~0.5s windows so we reason about sections, not single hits.
    win = max(1, int(0.5 * fps))
    n_win = len(drum) // win
    if n_win < 2:
        return []
    dm = np.array([drum[i * win:(i + 1) * win].mean() for i in range(n_win)])
    en = np.array([s_e[i * win:(i + 1) * win].mean() for i in range(n_win)])

    # THE break tell: is there a SUSTAINED harmonic bed between the hits? Take each
    # window's per-frequency 25th-percentile (the floor that holds when the drums aren't
    # hitting). A pad/bass/vocal lifts that floor; loud drum transients don't (they're
    # brief). So a low floor vs the window's average = the band dropped out = exposed
    # break. Loudness-independent (it's a ratio), unlike raw peak-vs-valley energy.
    exposed = np.empty(n_win)
    for i in range(n_win):
        Sw = S[i * win:(i + 1) * win]
        floor = np.percentile(Sw, 25, axis=0).sum()
        avg = Sw.sum() / Sw.shape[0]
        exposed[i] = 1.0 - min(1.0, floor / (avg + 1e-9))

    # Onset rate per window: count percussive peaks (real drum hits, not hiss).
    thr = p_e.mean() + 0.5 * p_e.std()
    pk = (p_e[1:-1] > thr) & (p_e[1:-1] >= p_e[:-2]) & (p_e[1:-1] >= p_e[2:])
    pk = np.concatenate([[False], pk, [False]])
    onset_rate = np.array([pk[i * win:(i + 1) * win].sum() / 0.5 for i in range(n_win)])

    energy_floor = np.median(en) * 0.15      # ignore near-silent windows
    # Exposed-drum window: gaps between hits (dynamic) + real hits (onsets) + broadband
    # percussive character (dm) so a staccato melody isn't mistaken for a break.
    hot = (exposed > score_gate) & (onset_rate >= 2.0) & (dm > 0.06) & (en > energy_floor)

    # Merge contiguous hot windows (bridge ≤1 cool window) into regions.
    regions = []
    i = 0
    bridge = 2
    while i < n_win:
        if hot[i]:
            j = i
            gap = 0
            while j < n_win and (hot[j] or gap < bridge):
                if hot[j]:
                    gap = 0
                else:
                    gap += 1
                j += 1
            # trim trailing cool windows
            end = j
            while end > i and not hot[end - 1]:
                end -= 1
            start_s = i * win / fps
            end_s = end * win / fps
            if end_s - start_s >= min_len_s:
                seg = exposed[i:end]
                regions.append({
                    "start": round(start_s, 2),
                    "end": round(end_s, 2),
                    "score": round(float(seg.mean()), 3),
                    "peak": round(float(seg.max()), 3),
                })
            i = j
        else:
            i += 1

    # Rank: strong AND a useful length (favour loopable, not one bar).
    for r in regions:
        length = r["end"] - r["start"]
        r["_rank"] = r["score"] * np.sqrt(min(length, 8.0))
    regions.sort(key=lambda r: r["_rank"], reverse=True)
    return regions[:top_n]


def _zero_cross(mono: np.ndarray, idx: int, search: int = 1024) -> int:
    lo, hi = max(1, idx - search), min(len(mono) - 1, idx + search)
    best, bestd = idx, search + 1
    for j in range(lo, hi):
        if (mono[j - 1] <= 0 < mono[j]) or (mono[j - 1] >= 0 > mono[j]):
            d = abs(j - idx)
            if d < bestd:
                bestd, best = d, j
    return best


def cut_region(wav_path: str, start_s: float, end_s: float, out_path: str) -> str:
    """Write the break region to its own WAV, snapped to zero crossings so it doesn't click."""
    audio, sr = sf.read(str(wav_path))
    mono = _to_mono(audio)
    a = _zero_cross(mono, int(start_s * sr))
    b = _zero_cross(mono, int(end_s * sr))
    sub = audio[a:b]
    subtype = sf.info(str(wav_path)).subtype
    sf.write(str(out_path), sub, sr, subtype=subtype)
    return out_path


def analyze(wav_path: str, top_n: int = 4) -> dict:
    audio, sr = sf.read(str(wav_path))
    mono = _to_mono(audio)
    dur = len(mono) / sr
    regions = find_breaks(mono, sr, top_n=top_n)

    # Read each region's tempo (reuse the key/bpm tempo detector).
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from key_bpm import _tempo  # noqa
        for r in regions:
            seg = mono[int(r["start"] * sr):int(r["end"] * sr)]
            bpm, conf = _tempo(seg, sr)
            r["bpm"] = bpm
            r.pop("_rank", None)
    except Exception:
        for r in regions:
            r.pop("_rank", None)
    return {"duration": round(dur, 2), "sr": sr, "breaks": regions}


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: break_finder.py <wav>"); sys.exit(1)
    wav = Path(sys.argv[1]).expanduser()
    r = analyze(str(wav))
    print(f"{wav.name}  ({r['duration']}s)")
    if not r["breaks"]:
        print("  no clear breaks found.")
    for i, b in enumerate(r["breaks"], 1):
        bpm = f"{b['bpm']} BPM" if b.get("bpm") else "—"
        print(f"  break {i}: {b['start']:6.2f}s → {b['end']:6.2f}s  "
              f"(score {b['score']}, {bpm})")


if __name__ == "__main__":
    main()
