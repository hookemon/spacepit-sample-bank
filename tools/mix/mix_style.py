#!/usr/bin/env python3
"""Learn a producer's session conventions from an Ableton set (.als) — read-only.

Reads the project file (gzipped XML) and reports: the track/group tree, the colour
scheme (which colours go with which kinds of track), and naming conventions. This is
the "watch how I group + colour" half of the mix-setup tool — done by reading saved
sets, since the Extensions SDK can't observe edits or even see track colour.

  python mix_style.py "/path/to/My Set.als"
"""
from __future__ import annotations
import gzip, sys, re
import xml.etree.ElementTree as ET
from pathlib import Path
from collections import defaultdict

TRACK_TAGS = ("AudioTrack", "MidiTrack", "GroupTrack", "ReturnTrack")
VOCAL_HINTS = ("vox", "vocal", "lead", "adlib", "ad-lib", "bgv", "hook", "verse", "rap", "sing", "harm")


def load(path):
    return ET.fromstring(gzip.decompress(Path(path).read_bytes()))


def _val(track, sub):
    e = track.find(sub)
    return e.get("Value") if e is not None else None


def read_tracks(root):
    tracks = []
    container = root.find(".//Tracks")
    if container is None:
        return tracks
    for t in list(container):
        if t.tag not in TRACK_TAGS:
            continue
        name = _val(t, "./Name/EffectiveName") or ""
        color = _val(t, "./Color")
        gid = _val(t, "./TrackGroupId")
        tracks.append({
            "id": int(t.get("Id")),
            "kind": t.tag.replace("Track", "").lower(),
            "name": name,
            "color": int(color) if color is not None else None,
            "group_id": int(gid) if gid is not None else -1,
        })
    return tracks


def analyze(path):
    root = load(path)
    tracks = read_tracks(root)
    by_id = {t["id"]: t for t in tracks}

    # group tree
    children = defaultdict(list)
    for t in tracks:
        if t["group_id"] != -1 and t["group_id"] in by_id:
            children[t["group_id"]].append(t)

    # colour scheme
    color_to_names = defaultdict(list)
    for t in tracks:
        if t["color"] is not None and t["kind"] != "return":
            color_to_names[t["color"]].append(t["name"])

    # vocal convention
    vocal_tracks = [t for t in tracks if any(h in t["name"].lower() for h in VOCAL_HINTS)]
    vocal_colors = defaultdict(int)
    for t in vocal_tracks:
        if t["color"] is not None:
            vocal_colors[t["color"]] += 1

    return {
        "tracks": tracks, "by_id": by_id, "children": children,
        "color_to_names": color_to_names, "vocal_tracks": vocal_tracks,
        "vocal_colors": vocal_colors,
    }


def report(path):
    a = analyze(path)
    tracks, children, by_id = a["tracks"], a["children"], a["by_id"]
    groups = [t for t in tracks if t["kind"] == "group"]
    print(f"  {len(tracks)} tracks · {len(groups)} groups · "
          f"{len([t for t in tracks if t['kind']=='audio'])} audio · "
          f"{len([t for t in tracks if t['kind']=='midi'])} midi")

    print("\n  GROUP STRUCTURE (how you organise):")
    top = [t for t in tracks if t["group_id"] == -1 and t["kind"] != "return"]
    for t in top:
        tag = "▸" if t["kind"] == "group" else "·"
        col = f"c{t['color']}" if t["color"] is not None else "—"
        print(f"    {tag} [{col:>4}] {t['name']}")
        for c in children.get(t["id"], []):
            ccol = f"c{c['color']}" if c["color"] is not None else "—"
            print(f"        └ [{ccol:>4}] {c['name']}")

    print("\n  COLOUR SCHEME (colour → tracks):")
    for color, names in sorted(a["color_to_names"].items(), key=lambda kv: -len(kv[1]))[:8]:
        sample = ", ".join(n for n in names if n)[:60]
        print(f"    colour {color:>3}  ×{len(names):<3} {sample}")

    if a["vocal_tracks"]:
        vc = sorted(a["vocal_colors"].items(), key=lambda kv: -kv[1])
        print(f"\n  VOCAL READ: {len(a['vocal_tracks'])} vocal-ish tracks "
              f"({', '.join(t['name'] for t in a['vocal_tracks'][:6])})")
        if vc:
            print(f"    → your vocal colour looks like colour {vc[0][0]} (used on {vc[0][1]} of them)")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: mix_style.py <set.als>"); sys.exit(1)
    p = Path(sys.argv[1]).expanduser()
    print(f"reading: {p.name}")
    report(str(p))
