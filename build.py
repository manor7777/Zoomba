#!/usr/bin/env python3
"""Stamp the version everywhere, then zip both packs into dist/Tiny_Tonics_v<version>.mcaddon.

  python3 build.py          build with the version in VERSION
  python3 build.py --bump   raise the patch number first (1.0.5 -> 1.0.6), then build

The version goes into both manifests (header, modules, BP->RP dependency), the visible pack
names ("Tiny Tonics v1.0.5 (Behavior)") and the output filename, so you can always tell builds apart.
The pack UUIDs never change, so Minecraft sees a newer version of the SAME pack.
"""
import json, pathlib, sys, zipfile

root = pathlib.Path(__file__).parent
vfile = root / "VERSION"
ver = vfile.read_text().strip()
if "--bump" in sys.argv:
    a, b, c = (int(x) for x in ver.split("."))
    ver = f"{a}.{b}.{c + 1}"
    vfile.write_text(ver + "\n")
vlist = [int(x) for x in ver.split(".")]

bp_path = root / "Tiny_Tonics_BP" / "manifest.json"
rp_path = root / "Tiny_Tonics_RP" / "manifest.json"
bp, rp = json.loads(bp_path.read_text()), json.loads(rp_path.read_text())
for m, label in ((bp, "Behavior"), (rp, "Resources")):
    m["header"]["version"] = vlist
    m["header"]["name"] = f"Tiny Tonics v{ver} ({label})"
    m["header"]["description"] = f"Potion of Youth and Potion of Growth - build v{ver}"
    for mod in m["modules"]:
        mod["version"] = vlist
for dep in bp["dependencies"]:
    if "uuid" in dep:
        dep["version"] = vlist
bp_path.write_text(json.dumps(bp, indent=2))
rp_path.write_text(json.dumps(rp, indent=2))

js = root / "Tiny_Tonics_BP" / "scripts" / "main.js"   # let the in-game message show which build is running
import re
js.write_text(re.sub(r'const PACK_VERSION = "[^"]*";', f'const PACK_VERSION = "{ver}";', js.read_text()))

for p in root.glob("Tiny_Tonics_*/**/*.json"):      # fail the build on broken JSON
    json.loads(p.read_text())

dist = root / "dist"
dist.mkdir(exist_ok=True)
for old in dist.glob("*.mcaddon"):                  # keep only the current build
    old.unlink()
out = dist / f"Tiny_Tonics_v{ver}.mcaddon"
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for pack in ("Tiny_Tonics_BP", "Tiny_Tonics_RP"):
        for f in sorted((root / pack).rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(root).as_posix())
print("built", out.name, out.stat().st_size, "bytes")
