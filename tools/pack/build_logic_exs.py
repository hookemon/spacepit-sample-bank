#!/usr/bin/env python3
"""Build a Logic Pro EXS24 instrument (.exs) from a captured patch's note WAVs.

The EXS format is reverse-engineered from a real Samples From Mars export (see REF below): a flat
sequence of fixed-size "TBOS" chunks — 1 instrument + N zones + 1 group + N samples + 1 params.
Each chunk = 84-byte header [01 01 00 type | int32 size | int32 index | int32 extra] + 'TBOS' + 64B
name + data. We clone the constant chunks (group, params) + the zone/sample shapes from the
reference, and write our roots / key ranges / sample paths into them.

  python build_logic_exs.py --instrument jp8000 --patch supersaw-1 --out ~/Desktop/EuroSAW.exs

Logic re-links samples by filename on first load, so point it at the patch's raw/ folder when asked.
"""
import argparse
import re
import struct
import sys
from pathlib import Path

import soundfile as sf

REF = Path("/Users/nickhook/Desktop/Samples From Mars/2600 From Mars/Logic EXS/2600 From Mars/Leads/HooverKraftLead.exs")
DATA = 84            # data region starts after 16B header + 4B TBOS + 64B name
NOTE_NAMES = ["c", "cs", "d", "ds", "e", "f", "fs", "g", "gs", "a", "as", "b"]


def note_to_midi(name: str) -> int:
    """Our WAV naming (slice-take): (octave+1)*12 + semitone, e.g. c2 -> 36, c4 -> 60."""
    m = re.match(r"([a-g]s?)(-?\d+)$", name.lower())
    if not m:
        return 60
    return NOTE_NAMES.index(m.group(1)) + (int(m.group(2)) + 1) * 12


def load_templates(path: Path):
    d = path.read_bytes()
    marks = [m.start() for m in re.finditer(b"TBOS", d)]
    tpl = {}
    for i, mk in enumerate(marks):
        start = mk - 16
        end = (marks[i + 1] - 16) if i + 1 < len(marks) else len(d)
        ctype = d[start + 3]
        tpl.setdefault(ctype, d[start:end])   # first chunk of each type = the template
    return tpl   # {0: instrument, 1: zone, 2: group, 3: sample, 4: params}


def _name(chunk: bytearray, name: str):
    nb = name.encode("latin1")[:63]
    chunk[20:20 + 64] = nb + b"\x00" * (64 - len(nb))


def _u32(chunk: bytearray, off: int, val: int):
    struct.pack_into("<I", chunk, off, val & 0xFFFFFFFF)


def _str(chunk: bytearray, off: int, size: int, s: str):
    sb = s.encode("latin1")[:size - 1]
    chunk[off:off + size] = sb + b"\x00" * (size - len(sb))


def build(instrument: str, patch: str, bank_root: Path, out: Path):
    tpl = load_templates(REF)
    for t in (0, 1, 2, 3, 4):
        if t not in tpl:
            raise SystemExit(f"reference EXS missing chunk type {t}")

    raw = bank_root / "instruments" / instrument / "patches" / patch / "raw"
    wavs = sorted([w for w in raw.glob("*.wav") if not w.name.startswith("_")])
    notes = []
    for w in wavs:
        m = re.search(r"_([a-g]s?-?\d+)_", w.name)
        if m:
            notes.append((note_to_midi(m.group(1)), w))
    notes.sort()
    if not notes:
        raise SystemExit(f"no note WAVs found in {raw}")
    n = len(notes)

    # key ranges: split the gaps between roots; edges fill to 0 / 127
    roots = [r for r, _ in notes]
    los, his = [], []
    for i, r in enumerate(roots):
        lo = 0 if i == 0 else (roots[i - 1] + r) // 2 + 1
        hi = 127 if i == n - 1 else (r + roots[i + 1]) // 2
        los.append(lo); his.append(hi)

    chunks = []

    # 1) INSTRUMENT — clone, set zone + sample counts
    instr = bytearray(tpl[0]); _name(instr, "(null)")
    _u32(instr, DATA + 4, n)      # zone count
    _u32(instr, DATA + 12, n)     # sample count
    chunks.append(bytes(instr))

    # 2) ZONES — one per note
    for i, (root, w) in enumerate(notes):
        info = sf.info(str(w))
        z = bytearray(tpl[1]); _name(z, f"Zone #{i + 1}"); _u32(z, 8, i)   # header index
        z[DATA + 1] = root & 0x7F
        z[DATA + 6] = los[i] & 0x7F          # key low   (TBOS+74)
        z[DATA + 7] = his[i] & 0x7F          # key high  (TBOS+75)
        _u32(z, DATA + 16, info.frames)      # cached sample length
        _u32(z, DATA + 20, 0)                # loop start  (disabled for v1)
        _u32(z, DATA + 24, info.frames - 1)  # loop end
        chunks.append(bytes(z))

    # 3) GROUP — clone verbatim
    chunks.append(bytes(tpl[2]))

    # 4) SAMPLES — one per note
    dirpath = str(raw)
    for i, (root, w) in enumerate(notes):
        info = sf.info(str(w))
        s = bytearray(tpl[3]); _name(s, w.name[:31]); _u32(s, 8, 0)
        _u32(s, DATA + 4, info.frames)
        _u32(s, DATA + 8, int(info.samplerate))
        depth = 24 if "24" in (info.subtype or "") else 16
        _u32(s, DATA + 12, depth)
        _str(s, DATA + 80, 256, dirpath)     # dir path
        _str(s, DATA + 336, 256, w.name)     # filename
        chunks.append(bytes(s))

    # 5) PARAMS — clone verbatim
    chunks.append(bytes(tpl[4]))

    out.write_bytes(b"".join(chunks))
    return out, n, roots


def selfcheck(path: Path, expect_n: int):
    """Round-trip: parse our own output, confirm chunk counts + zone roots before Logic ever sees it."""
    d = path.read_bytes()
    marks = [m.start() for m in re.finditer(b"TBOS", d)]
    counts = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
    roots = []
    for mk in marks:
        t = d[mk - 16 + 3]; counts[t] = counts.get(t, 0) + 1
        if t == 1:
            roots.append(d[mk - 16 + DATA + 1])
    ok = counts.get(1) == expect_n and counts.get(3) == expect_n and counts.get(0) == 1 and counts.get(4) == 1
    return ok, counts, roots


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--instrument", required=True)
    ap.add_argument("--patch", required=True)
    ap.add_argument("--bank-root", default=None)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    bank_root = Path(a.bank_root) if a.bank_root else Path(__file__).resolve().parents[2]
    out = Path(a.out).expanduser()
    out, n, roots = build(a.instrument, a.patch, bank_root, out)
    ok, counts, got_roots = selfcheck(out, n)
    print(f"✓ wrote {out}  ({out.stat().st_size} bytes)")
    print(f"  chunks: instrument={counts[0]} zones={counts[1]} group={counts[2]} samples={counts[3]} params={counts[4]}")
    print(f"  roots (MIDI): {got_roots}")
    print(f"  self-check: {'PASS' if ok else 'FAIL — structure off'}")
    print(f"  → in Logic: load this .exs into a Sampler; when it asks for samples, point at the patch raw/ folder.")
    if not ok:
        sys.exit(2)


if __name__ == "__main__":
    main()
