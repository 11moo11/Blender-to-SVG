"""Bounced light: whatever a Cycles render has that the direct-light layers lack.

A small render is compared, surface by surface, with the direct light worked out
by the exporter. The difference becomes gradients on their own Screen layers.
"""

import math
import os
import tempfile

import bpy
import numpy as np
from mathutils import Vector

from . import gradient

RENDER_WIDTH = 720
RENDER_SAMPLES = 96
DEFAULT_BOUNCES = 4
MAX_PIXELS = 1400  # per surface, for fitting
FLAT = 5 / 255  # change in colour too small to need a gradient
FAINT = 3 / 255  # another gradient must add at least this much
BIG = 0.03  # share of the frame from which a surface gets extra gradients
LAYERS = 4  # most gradients stacked on one surface
SMOOTH = 25  # bounced light has no sharp bands, so its stops are smoothed harder
SEAM = 0.25  # pixels each shape grows, to close hairlines without doubling up


def render(scene, width):
    """Render with bounced light. Returns (height, width, 3) as displayed, top row first."""
    if not hasattr(scene, "cycles"):
        raise RuntimeError("Bounced light needs the Cycles add-on to be enabled")
    settings, cycles = scene.render, scene.cycles
    image_settings = settings.image_settings
    changes = [
        (settings, "engine", "CYCLES"),
        (settings, "resolution_percentage",
         max(1, min(100, math.ceil(100 * width / settings.resolution_x)))),
        (settings, "use_compositing", False),
        (settings, "use_sequencer", False),
        (settings, "use_border", False),
        (settings, "use_motion_blur", False),
        (settings, "film_transparent", False),
        (settings, "dither_intensity", 0.0),
        (cycles, "samples", RENDER_SAMPLES),
        (cycles, "use_denoising", True),
        (cycles, "max_bounces", max(cycles.max_bounces, DEFAULT_BOUNCES)),
        (cycles, "diffuse_bounces", cycles.diffuse_bounces or DEFAULT_BOUNCES),
    ]
    if hasattr(image_settings, "media_type"):
        changes.append((image_settings, "media_type", "IMAGE"))
    changes += [
        (image_settings, "file_format", "PNG"),
        (image_settings, "color_mode", "RGB"),
        (image_settings, "color_depth", "16"),
    ]
    if scene.camera.data.dof.use_dof:
        changes.append((scene.camera.data.dof, "use_dof", False))

    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "bounce.png")
    changes.append((settings, "filepath", path))
    # Read every setting before changing any: some change their neighbours.
    saved = [(target, name, getattr(target, name)) for target, name, _ in changes]
    image = None
    try:
        for target, name, value in changes:
            setattr(target, name, value)
        bpy.ops.render.render(write_still=True, scene=scene.name)
        image = bpy.data.images.load(path)
        image.colorspace_settings.name = "Non-Color"
        width, height = image.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
    finally:
        # Restored in the same order, so a format is back before its colour depth.
        for target, name, value in saved:
            try:
                setattr(target, name, value)
            except (TypeError, ValueError):
                pass  # not offered by the restored format, so it was never in use
        if image:
            bpy.data.images.remove(image)
        if os.path.exists(path):
            os.remove(path)
        os.rmdir(folder)
    return pixels.reshape(height, width, 4)[::-1, :, :3].astype(np.float64)


def surface_map(camera, view, owners, width, height):
    """Which surface each render pixel shows (-1 for none)."""
    x, y = np.meshgrid((np.arange(width) + 0.5) * camera.width / width,
                       (np.arange(height) + 0.5) * camera.height / height)
    positions = np.column_stack((x.ravel(), y.ravel()))
    origins, directions = camera.rays(positions)
    found = np.full(len(positions), -1)
    for i, (origin, direction) in enumerate(zip(origins.tolist(), directions.tolist())):
        index = view.ray_cast(origin, direction)[2]
        if index is not None:
            found[i] = owners[index]
    return positions.reshape(height, width, 2), found.reshape(height, width)


def inner(ids):
    """Pixels whose eight neighbours show the same surface."""
    padded = np.pad(ids, 1, mode="edge")
    same = ids >= 0
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            same &= padded[1 + dy:padded.shape[0] - 1 + dy, 1 + dx:padded.shape[1] - 1 + dx] == ids
    return same


def smooth_pixels(image, ids, limit=0.06):
    """Pixels away from sharp steps in direct light, where a small render is unreliable."""
    steep = np.zeros(ids.shape, dtype=bool)
    for axis in (0, 1):
        step = (np.abs(np.diff(image, axis=axis)).max(axis=2) > limit) & (np.diff(ids, axis=axis) == 0)
        low = [slice(None), slice(None)]
        high = [slice(None), slice(None)]
        low[axis], high[axis] = slice(0, -1), slice(1, None)
        steep[tuple(low)] |= step
        steep[tuple(high)] |= step
    return ~steep


def guesses_for(samples, weights, pools, base_guesses):
    """Starting ellipses: light pools (bounce makes halos around them) and the whole surface."""
    centre = (samples * weights[:, None]).sum(axis=0) / weights.sum()
    extent = float(np.hypot(*(samples - centre).T).max()) or 1.0
    guesses = list(base_guesses)
    for cx, cy, a, b, angle, _ in pools:
        guesses.append((cx, cy, a * 1.6, b * 1.6, angle, None))
    guesses.append((centre[0], centre[1], extent, extent, 0.0, None))
    return guesses
