"""Bounced light: whatever a render of the scene has that the direct-light layers lack.

A small render is compared, surface by surface, with the direct light worked out
by the exporter. The difference becomes gradients on their own Screen layers.
"""

import math
import os
import tempfile

import bpy
import numpy as np
from mathutils import Vector

from . import cutout, gradient

RENDER_WIDTH = 720
RENDER_SAMPLES = 96
MAX_PIXELS = 1400  # per surface, for fitting
FLAT = 5 / 255  # change in colour too small to need a gradient
FAINT = 3 / 255  # another gradient must add at least this much
BIG = 0.03  # share of the frame from which a surface gets extra gradients
LAYERS = 2  # most gradients stacked on one surface
SOFTEN = 2.0  # render pixels the light on a rounded object is smoothed over
AFAR = 24.0  # and the much wider reach used where little of it can be seen
JUMP = 0.03  # change in depth between neighbouring pixels that parts two things
CLOSE = 3 / 255  # how far one gradient may stray on a rounded object
SCRAP = 40  # render pixels below which a parted piece goes with its neighbour
SMOOTH = 200  # bounced light has no sharp bands, so its stops are smoothed harder
PULL = 0.004  # how firmly the first gradient keeps the surface's hue
WHITE = 0.12  # a surface showing less than this of its bounced light counts as nearly white
SETTLE = 0.00005  # how firmly its stops with little to go on rest at its usual value
HIDDEN = 0.01  # a colour channel that shows less than this is pulled toward the others


def render(scene, width):
    """Render as the scene is set up. Returns (height, width, 3) as displayed, top row first.

    The scene's own engine and light path settings are used, so the result has
    as much bounce as the user sees in Blender's rendered view.
    """
    settings = scene.render
    image_settings = settings.image_settings
    changes = []
    if settings.engine not in ("CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        changes.append((settings, "engine", "CYCLES"))  # Workbench has no lighting to copy
    engine = changes[0][2] if changes else settings.engine
    changes += [
        (settings, "resolution_percentage",
         max(1, min(100, math.ceil(100 * width / settings.resolution_x)))),
        (settings, "use_compositing", False),
        (settings, "use_sequencer", False),
        (settings, "use_border", False),
        (settings, "use_motion_blur", False),
        (settings, "film_transparent", False),
        (settings, "dither_intensity", 0.0),
    ]
    if engine == "CYCLES":
        changes += [(scene.cycles, "samples", RENDER_SAMPLES), (scene.cycles, "use_denoising", True)]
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
    """Which surface each render pixel shows (-1 for none), and how far off it is."""
    x, y = np.meshgrid((np.arange(width) + 0.5) * camera.width / width,
                       (np.arange(height) + 0.5) * camera.height / height)
    positions = np.column_stack((x.ravel(), y.ravel()))
    origins, directions = camera.rays(positions)
    found = np.full(len(positions), -1)
    depth = np.zeros(len(positions))
    for i, (origin, direction) in enumerate(zip(origins.tolist(), directions.tolist())):
        _, _, index, distance = view.ray_cast(origin, direction)
        if index is not None:
            found[i], depth[i] = owners[index], distance
    return positions.reshape(height, width, 2), found.reshape(height, width), depth.reshape(height, width)


def regions(mask, depth):
    """Label the connected parts of a mask (-1 outside), parting pixels where the depth jumps."""
    labels = np.full(mask.shape, -1)
    parent = []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for row in np.nonzero(mask.any(axis=1))[0]:
        line, far = mask[row], depth[row]
        joined = line[:-1] & line[1:] & (np.abs(np.diff(far)) <= JUMP * far[:-1])
        starts = np.nonzero(line & ~np.concatenate(([False], joined)))[0]
        ends = np.nonzero(line & ~np.concatenate((joined, [False])))[0] + 1
        up = line & mask[row - 1] & (np.abs(far - depth[row - 1]) <= JUMP * far) if row else np.zeros_like(line)
        for start, end in zip(starts, ends):
            run = len(parent)
            parent.append(run)
            labels[row, start:end] = run
            if row:
                for above in np.unique(labels[row - 1, start:end][up[start:end]]):
                    parent[root(above)] = root(run)
    if not parent:
        return labels
    labels[mask] = np.array([root(i) for i in range(len(parent))])[labels[mask]]
    # A sliver on its own would be shaded from a few doubtful pixels.
    scrap = mask & (np.bincount(labels[mask], minlength=len(parent))[labels] < SCRAP)
    joined = np.pad(np.where(scrap, -1, labels), 1, constant_values=-1)
    loose = np.pad(scrap, 1)
    for _ in range(SCRAP):
        for shift, axis in ((1, 0), (-1, 0), (1, 1), (-1, 1)):
            near = np.roll(joined, shift, axis)
            take = loose & (joined < 0) & (near >= 0)
            joined[take] = near[take]
    return np.where(joined[1:-1, 1:-1] >= 0, joined[1:-1, 1:-1], labels)


def soften(values, weights, mask):
    """(H, W, 3) values averaged with their neighbours in the mask, those that show counting most."""
    counted = [weights[..., channel] * mask for channel in range(3)]
    totals = [values[..., channel] * counted[channel] for channel in range(3)]
    far = np.stack([cutout.blur(totals[c], AFAR) for c in range(3)], axis=-1)
    far_weight = np.stack([cutout.blur(counted[c], AFAR) for c in range(3)], axis=-1)
    far = far / np.maximum(far_weight, 1e-12)
    # A channel that hardly shows could be anything: lean it on the others.
    grey = (far * far_weight).sum(axis=-1, keepdims=True) / np.maximum(far_weight.sum(axis=-1, keepdims=True), 1e-12)
    far = (far * far_weight + HIDDEN * grey) / (far_weight + HIDDEN)
    return np.stack([(cutout.blur(totals[c], SOFTEN) + HIDDEN * far[..., c])
                     / (cutout.blur(counted[c], SOFTEN) + HIDDEN) for c in range(3)], axis=-1)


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
