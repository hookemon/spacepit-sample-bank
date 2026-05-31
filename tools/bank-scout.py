#!/usr/bin/env python3
"""
Read-only scout for the spacepit sample bank.

Counts audio per instrument and flags scaffolded-but-empty instruments
(your capture to-do list). PURE READ — never writes, moves, or deletes anything.

Run: python3 tools/bank-scout.py
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTR = ROOT / "instruments"
AUDIO_EXT = {".wav", ".aif", ".aiff", ".flac"}


def count_audio(folder: Path) -> int:
    n = 0
    for dirpath, _dirs, files in os.walk(folder):
        for f in files:
            if Path(f).suffix.lower() in AUDIO_EXT:
                n += 1
    return n


def main() -> None:
    if not INSTR.is_dir():
        print("No instruments/ folder found.")
        return

    rows = []
    for d in sorted(INSTR.iterdir()):
        if not d.is_dir():
            continue
        total = count_audio(d)
        subs = []
        for sub in ("loops", "kits", "patches", "exports"):
            p = d / sub
            if p.is_dir() and count_audio(p) > 0:
                subs.append(sub)
        rows.append((d.name, total, subs))

    total_samples = sum(r[1] for r in rows)
    captured = [r for r in rows if r[1] > 0]
    empty = [r for r in rows if r[1] == 0]

    print(f"sample bank: {len(rows)} instruments, {total_samples} audio files total\n")
    print("captured:")
    for name, n, subs in sorted(captured, key=lambda r: -r[1]):
        extra = f"   [{', '.join(subs)}]" if subs else ""
        print(f"  {name:<14} {n:>4} files{extra}")

    if empty:
        print(f"\nscaffolded, still need capture ({len(empty)}):")
        for name, _n, _s in empty:
            print(f"  {name}")
    else:
        print("\nevery instrument folder has audio. nice.")


if __name__ == "__main__":
    main()
