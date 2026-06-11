#!/usr/bin/env python3
"""Flip a break (or any drum loop) into a KIT — slice it into its hits, name each one
(kick / snare / hat…), and keep one clean example of each. Pure numpy.

The SP-1200 move: pull the individual drums back out of a chopped break so you can
re-sequence them. A Live extension then builds a playable Drum Rack from the result.

  python break_kit.py break.wav            # report the slices it found + their type
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import soundfile as sf

# Ableton Drum Rack default map (C1 = 36 = kick).
KIT_NOTES = {
    "kick": 36, "rim": 37, "snare": 38, "clap": 39, "tom": 41,
    "closed_hat": 42, "open_hat": 46, "perc": 43, "cymbal": 49,
}
KIT_ORDER = ["kick", "snare", "clap", "closed_hat", "open_hat", "tom", "rim", "perc", "cymbal"]


def _to_mono(a):
    return a.mean(axis=1) if a.ndim > 1 else a


def find_onsets(mono, sr, win=512, hop=256, k=1.4, min_gap_s=0.045):
    """Onset frame indices from the ENERGY envelope (loudness rise), not spectral flux.
    A kick lights up only a couple of low FFT bins while a hat lights up hundreds, so
    summed flux always buries the kick — but a kick is LOUD, so an energy-rise detector
    catches it. Adaptive local threshold + minimum spacing (no double triggers)."""
    n_frames = max(1, (len(mono) - win) // hop + 1)
    env = np.empty(n_frames)
    for i in range(n_frames):
        f = mono[i * hop:i * hop + win]
        env[i] = np.sqrt(np.mean(f * f) + 1e-12)
    env = np.log1p(env * 50.0)                       # compress dynamics
    nov = np.maximum(0.0, np.diff(env, prepend=env[0]))
    if nov.max() <= 0:
        return [], hop
    wl = max(1, int(0.12 * sr / hop))
    local = np.convolve(nov, np.ones(2 * wl + 1) / (2 * wl + 1), mode="same")
    thr = local + k * nov.std()
    min_gap = int(min_gap_s * sr / hop)
    onsets, last = [], -10_000
    for i in range(1, n_frames - 1):
        if nov[i] > thr[i] and nov[i] >= nov[i - 1] and nov[i] >= nov[i + 1] and (i - last) >= min_gap:
            onsets.append(i); last = i
    return onsets, hop


def _band_ratio(seg, sr, lo, hi):
    n = len(seg)
    if n < 16:
        return 0.0
    mag = np.abs(np.fft.rfft(seg * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    band = mag[(freqs >= lo) & (freqs < hi)].sum()
    tot = mag.sum() + 1e-9
    return float(band / tot)


def _centroid(seg, sr):
    n = len(seg)
    mag = np.abs(np.fft.rfft(seg * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    return float((freqs * mag).sum() / (mag.sum() + 1e-9))


def classify(seg, sr, dur=None):
    """Name a single hit from its spectral balance + length. `seg` should be the ATTACK
    (first ~100ms) so a long tail or the next hit doesn't pollute the centroid; `dur` is
    the full hit length, used only to tell a closed hat from an open one."""
    if dur is None:
        dur = len(seg) / sr
    low = _band_ratio(seg, sr, 20, 150)        # kick sub
    body = _band_ratio(seg, sr, 100, 2500)     # kick/snare body + crack
    air = _band_ratio(seg, sr, 5000, sr / 2)   # cymbals/hats
    cen = _centroid(seg, sr)

    if low > 0.40 and cen < 700:               # sub-heavy, dark → kick
        return "kick"
    if air > 0.55 and body < 0.25:             # almost all top, no body → hat
        return "open_hat" if dur > 0.12 else "closed_hat"
    if body > 0.30:                            # has low-mid body (even under noise) → snare
        return "snare"
    if cen > 4000:
        return "closed_hat"
    return "perc"


def _rms(x):
    return float(np.sqrt(np.mean(x ** 2) + 1e-12))


def _decay_len(seg, sr, drop_db=-20.0):
    """How long the SOUND actually rings (peak → -20 dB), not the gap to the next hit.
    This is what separates a closed hat (~50ms) from an open one (~250ms)."""
    a = np.abs(seg)
    peak = a.max() + 1e-9
    above = np.where(a > peak * 10 ** (drop_db / 20.0))[0]
    return (above[-1] / sr) if len(above) else len(seg) / sr


def build_kit(wav_path, out_dir=None, max_pads=8):
    """Slice → classify → keep the strongest example of each drum type. Returns pad list
    [{type, note, path?, rms, start, dur}]. Writes WAVs only if out_dir is given."""
    audio, sr = sf.read(str(wav_path))
    mono = _to_mono(audio)
    onsets, hop = find_onsets(mono, sr)
    if not onsets:
        return {"sr": sr, "pads": [], "hits": 0}

    bounds = [o * hop for o in onsets] + [len(mono)]
    best = {}  # type -> (rms, start_sample, end_sample, segment_stereo)
    hits = 0
    for i in range(len(bounds) - 1):
        a, b = bounds[i], min(bounds[i + 1], bounds[i] + int(0.6 * sr))
        if b - a < int(0.02 * sr):
            continue
        seg_mono = mono[a:b]
        attack = mono[a:a + int(0.10 * sr)]          # first 100ms = the drum's identity
        kind = classify(attack, sr, dur=_decay_len(seg_mono, sr))
        hits += 1
        r = _rms(seg_mono)
        if kind not in best or r > best[kind][0]:
            best[kind] = (r, a, b)

    stem = Path(wav_path).stem
    pads = []
    for kind in KIT_ORDER:
        if kind not in best:
            continue
        r, a, b = best[kind]
        pad = {"type": kind, "note": KIT_NOTES[kind], "rms": round(r, 4),
               "start": round(a / sr, 3), "dur": round((b - a) / sr, 3)}
        if out_dir:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            out = Path(out_dir) / f"{stem}_{kind}.wav"
            sf.write(str(out), audio[a:b], sr, subtype=sf.info(str(wav_path)).subtype)
            pad["path"] = str(out)
        pads.append(pad)
        if len(pads) >= max_pads:
            break
    return {"sr": sr, "hits": hits, "pads": pads}


# Our kit type → the element name the Move drum-rack builder reads from filenames.
TYPE_TO_ELEMENT = {
    "kick": "kick", "snare": "snare", "clap": "clap", "tom": "tom", "rim": "rim",
    "closed_hat": "hh-closed", "open_hat": "hh-open", "perc": "perc", "cymbal": "crash",
}


def to_move_rack(pads, out_dir, kit_name="kit"):
    """Build a Move-ready DrumCell Drum Rack (.adg) from selected kit pads. DrumCell is
    Move's drum device, so this .adg drags into Live → Export to Move. Copies each pad's
    WAV under the element name the rack builder expects (hh-closed, hh-open, …)."""
    import shutil
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pack"))
    from build_ableton_drum_rack import build_drum_rack_from_wavs

    move_dir = Path(out_dir) / "move"
    move_dir.mkdir(parents=True, exist_ok=True)
    wavs = []
    for p in pads:
        src = p.get("path")
        if not src or not Path(src).exists():
            continue
        elem = TYPE_TO_ELEMENT.get(p.get("type"), p.get("type") or "perc")
        dst = move_dir / f"{elem}.wav"
        shutil.copy2(src, dst)
        wavs.append(dst)
    if not wavs:
        return {"written": False, "error": "no pad WAVs"}
    return build_drum_rack_from_wavs(wavs, move_dir / f"{kit_name}.adg")


def main():
    if len(sys.argv) < 2:
        print("usage: break_kit.py <wav>"); sys.exit(1)
    wav = Path(sys.argv[1]).expanduser()
    r = build_kit(str(wav))
    print(f"{wav.name}: {r['hits']} hits → {len(r['pads'])} kit pads")
    for p in r["pads"]:
        print(f"  {p['type']:11s} note {p['note']}  @ {p['start']:.2f}s  ({p['dur']:.2f}s, rms {p['rms']})")


if __name__ == "__main__":
    main()
