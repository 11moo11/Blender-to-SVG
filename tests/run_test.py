"""Export the test scene, render it, and compare the two.

    pip install bpy numpy pillow playwright
    python tests/run_test.py OUTPUT_FOLDER [Standard|AgX]
"""

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

import bpy  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import blender_svg_export  # noqa: E402
import make_scene  # noqa: E402

out = os.path.abspath(sys.argv[1])
transform = sys.argv[2] if len(sys.argv) > 2 else "Standard"
os.makedirs(out, exist_ok=True)

scene = make_scene.build(transform)
blender_svg_export.register()
svg = os.path.join(out, "scene.svg")
scene.svg_light_export.filepath = svg
start = time.time()
assert bpy.ops.svgle.export() == {"FINISHED"}
print("export: %.1fs, %d KB" % (time.time() - start, os.path.getsize(svg) // 1024))

scene.render.filepath = os.path.join(out, "render.png")
bpy.ops.render.render(write_still=True)

subprocess.run(["node", os.path.join(ROOT, "tests", "rasterize.js"), svg, os.path.join(out, "svg.png")], check=True)

a = np.array(Image.open(os.path.join(out, "render.png")).convert("RGB"), float)
b = np.array(Image.open(os.path.join(out, "svg.png")).convert("RGB"), float)
difference = np.abs(a - b).max(axis=2)
print("difference (0-255): mean %.2f, median %.1f, 95th %.1f, 99th %.1f" % (
    difference.mean(), np.median(difference), np.percentile(difference, 95), np.percentile(difference, 99)))
Image.fromarray(np.clip(difference * 5, 0, 255).astype(np.uint8)).save(os.path.join(out, "difference_x5.png"))
sheet = Image.new("RGB", (a.shape[1] * 2 + 16, a.shape[0]), "white")
sheet.paste(Image.open(os.path.join(out, "render.png")), (0, 0))
sheet.paste(Image.open(os.path.join(out, "svg.png")), (a.shape[1] + 16, 0))
sheet.save(os.path.join(out, "side_by_side.png"))

# The bpy module can hang while shutting down, so leave directly.
sys.stdout.flush()
os._exit(0)
