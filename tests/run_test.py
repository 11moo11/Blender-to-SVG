"""Export the test scene, render it, and compare the two.

    pip install bpy numpy pillow playwright
    python tests/run_test.py OUTPUT_FOLDER [Standard|AgX]
"""

import os
import re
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

# The most each export may differ from its render, out of 255 on average.
LIMITS = {"stage": 3.5, "monkey": 3.5, "smooth": 5.0, "cutout": 4.0}
# A bright white room in Cycles is the hardest case for bounced light: only a few
# gradients stand in for reflections off every wall.
BOUNCED_LIMITS = dict(LIMITS, smooth=8.5)
# Solid fills cannot match pixel for pixel, but the picture's average colour must.
SOLID_LIMIT = 4.0
BUILDERS = {"stage": lambda: make_scene.build(transform), "monkey": make_scene.build_monkey,
            "smooth": make_scene.build_smooth, "cutout": make_scene.build_cutout}

out = os.path.abspath(sys.argv[1])
transform = sys.argv[2] if len(sys.argv) > 2 else "Standard"
os.makedirs(out, exist_ok=True)
failed = []


def compare(name, svg, scene, limit):
    """Render the scene, draw the SVG and report how far apart they are."""
    render, raster = os.path.join(out, name + "_render.png"), os.path.join(out, name + "_svg.png")
    scene.render.filepath = render
    bpy.ops.render.render(write_still=True)
    subprocess.run(["node", os.path.join(ROOT, "tests", "rasterize.js"), svg, raster], check=True)

    a = np.array(Image.open(render).convert("RGB"), float)
    b = np.array(Image.open(raster).convert("RGB"), float)
    difference = np.abs(a - b).max(axis=2)
    print("%s: %d KB, difference mean %.2f, 99th percentile %.1f (limit %.1f)" % (
        name, os.path.getsize(svg) // 1024, difference.mean(), np.percentile(difference, 99), limit))
    if difference.mean() > limit:
        failed.append(name)
    Image.fromarray(np.clip(difference * 5, 0, 255).astype(np.uint8)).save(os.path.join(out, name + "_difference_x5.png"))
    sheet = Image.new("RGB", (a.shape[1] * 2 + 16, a.shape[0]), "white")
    sheet.paste(Image.open(render), (0, 0))
    sheet.paste(Image.open(raster), (a.shape[1] + 16, 0))
    sheet.save(os.path.join(out, name + "_side_by_side.png"))


def compare_solid(name, svg, scene):
    """Solid fills must hold no gradients and keep the render's average colour."""
    render, raster = os.path.join(out, name + "_render.png"), os.path.join(out, name + "_svg.png")
    scene.render.filepath = render
    bpy.ops.render.render(write_still=True)
    subprocess.run(["node", os.path.join(ROOT, "tests", "rasterize.js"), svg, raster], check=True)
    a = np.array(Image.open(render).convert("RGB"), float).mean(axis=(0, 1))
    b = np.array(Image.open(raster).convert("RGB"), float).mean(axis=(0, 1))
    gradients = open(svg).read().count('fill="url(#')
    print("%s: %d KB, %d gradients, average colour off by %.2f (limit %.1f)" % (
        name, os.path.getsize(svg) // 1024, gradients, np.abs(a - b).max(), SOLID_LIMIT))
    if gradients or np.abs(a - b).max() > SOLID_LIMIT:
        failed.append(name)


for name, limit in LIMITS.items():
    scene = BUILDERS[name]()
    if not hasattr(bpy.types.Scene, "svg_light_export"):
        blender_svg_export.register()
    svg = os.path.join(out, name + ".svg")
    scene.svg_light_export.filepath = svg
    scene.svg_light_export.lighting = "BOTH"
    # The bounced export copies the scene's own light path settings.
    scene.cycles.max_bounces = 8
    scene.cycles.diffuse_bounces = 4
    before = (scene.render.engine, scene.cycles.samples, scene.cycles.max_bounces,
              scene.render.resolution_percentage, scene.render.filepath)
    start = time.time()
    assert bpy.ops.svgle.export() == {"FINISHED"}
    print("%s: exported both in %.1fs" % (name, time.time() - start))
    assert before == (scene.render.engine, scene.cycles.samples, scene.cycles.max_bounces,
                      scene.render.resolution_percentage, scene.render.filepath), "render settings not restored"

    # The direct version is held against a render without reflected light.
    scene.cycles.max_bounces = 0
    compare(name, svg, scene, limit)
    if name == "smooth":
        # Each curved object must be one shape, not one per facet.
        shapes = open(svg).read().count('id="BL-Shape-')
        print("smooth: %d shapes" % shapes)
        if shapes > 8:
            failed.append("smooth shapes")
    if name == "cutout":
        # The card must be traced around its picture, ring-shaped hole and all.
        outline = re.search(r'id="BL-Shape-card-\d+"[^>]*? d="([^"]+)"', open(svg).read())
        rings = outline.group(1).count("M") if outline else 0
        print("cutout: card drawn as %d outlines" % rings)
        if rings < 3:
            failed.append("cutout outline")

    scene.cycles.max_bounces = 8
    scene.cycles.diffuse_bounces = 4
    scene.cycles.samples = 256
    scene.cycles.use_denoising = True
    compare(name + "_bounced", os.path.join(out, name + "_bounced.svg"), scene, BOUNCED_LIMITS[name])

    scene.svg_light_export.fill = "SOLID"
    scene.cycles.samples = 64
    scene.cycles.use_denoising = False
    assert bpy.ops.svgle.export() == {"FINISHED"}
    compare_solid(name + "_bounced_solid", os.path.join(out, name + "_bounced_solid.svg"), scene)
    scene.cycles.max_bounces = 0
    compare_solid(name + "_solid", os.path.join(out, name + "_solid.svg"), scene)

# Textures: a flat fill cannot show their detail, but their colours must come through.
scene = make_scene.build_textured()
if not hasattr(bpy.types.Scene, "svg_light_export"):
    blender_svg_export.register()
scene.svg_light_export.filepath = os.path.join(out, "textured.svg")
scene.svg_light_export.lighting = "BOTH"
scene.svg_light_export.fill = "SOLID"
scene.cycles.max_bounces = 8
scene.cycles.diffuse_bounces = 4
assert bpy.ops.svgle.export() == {"FINISHED"}
compare_solid("textured_bounced_solid", os.path.join(out, "textured_bounced_solid.svg"), scene)
scene.cycles.max_bounces = 0
compare_solid("textured_solid", os.path.join(out, "textured_solid.svg"), scene)
# The traced layer must be there, and be the only place the textures' detail is.
traced = open(os.path.join(out, "textured_solid.svg")).read().count('id="BL-Trace-')
print("textured: %d traced shapes" % traced)
if traced < 8:
    failed.append("traced textures")

print("FAILED: " + ", ".join(failed) if failed else "all scenes within limits")

# The bpy module can hang while shutting down, so leave directly.
sys.stdout.flush()
os._exit(1 if failed else 0)
