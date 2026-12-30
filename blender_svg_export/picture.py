"""Textures and pictures traced into colour shapes that work with the other layers.

The flat and light layers give each surface one paint colour, lit. These shapes
hold only how the paint differs from that average: darker parts are multiplied
over the drawing and lighter parts dodged onto it. Lighting, shadows and sharp
edges all still come from the layers underneath.
"""

import numpy as np

from . import cutout, geometry
from .scene import to_display

LOW, HIGH = np.log(0.05), np.log(4.0)  # the darkest and lightest a shape may make its surface
FEWEST = 30  # pixels below which an object is left to its flat colour
SAME = 5 / 255  # differences closer than this are one difference
PLAIN = 0.05  # a shape changing the colour by less than this share does nothing
SPECK = 20.0  # smallest island or hole, in pixels of the picture
TOLERANCE = 0.7  # how far an outline may stray, in pixels of the picture
MAX_POINTS = 20000  # per shape


def layer(scene, camera, paint, levels, verts, colours, hex_color, path_data, reference=None):
    """(defs, lines) for the picture layer, or two empty lists.

    `levels` gives, per surface, the light it is under where it is lit: the
    differences are worked out as they will look there.

    With `reference`, the light that paint is shown under, the shapes are instead
    the paint's own colours, to lie underneath the lighting.
    """
    if paint is None:
        return [], []
    height, width = paint.labels.shape
    scale = np.array((camera.width / width, camera.height / height))
    if reference is None:
        ratios = differences(scene, paint, levels)
        values = (np.clip(np.log(ratios), LOW, HIGH) - LOW) / (HIGH - LOW)
    else:
        values = painted_colours(scene, paint, reference)

    groups = {}
    for index, surface in enumerate(paint.surfaces):
        if surface.material.pictured:
            groups.setdefault((surface.owner, surface.material.name), []).append(index)

    defs, darker, lighter = [], [], []
    for number, members in enumerate(groups.values()):
        mask = np.isin(paint.labels, members) & (paint.alpha > 0.5)
        if mask.sum() < FEWEST:
            continue
        clip = geometry.outline(verts, [t for i in members for t in paint.surfaces[i].cells])
        if not clip:
            continue
        rows, cols = np.nonzero(mask)
        top, left = max(rows.min() - 4, 0), max(cols.min() - 4, 0)
        window = (slice(top, rows.max() + 5), slice(left, cols.max() + 5))
        shapes = trace(values[window], mask[window], colours)
        if reference is None:
            shapes = [(loops, np.exp(value * (HIGH - LOW) + LOW)) for loops, value in shapes]
            if not any(np.abs(ratio - 1).max() > PLAIN for _, ratio in shapes):
                continue
        elif len(shapes) < 2:
            continue  # its flat colour says as much

        name = safe(paint.surfaces[members[0]].object_name)
        clip_id = "picture%d" % number
        defs.append('<clipPath id="%s"><path clip-rule="evenodd" d="%s"/></clipPath>' % (clip_id, path_data(clip)))
        paths = [path_data([(loop + (left, top)) * scale for loop in loops] if loops else clip)
                 for loops, _ in shapes]
        if reference is not None:
            lighter.append('<g id="BL-Picture-%s-%d" clip-path="url(#%s)">' % (name, number, clip_id))
            for i, (_, colour) in enumerate(shapes):
                lighter.append('<path id="BL-Trace-%s-%d-%d" fill="%s" fill-rule="evenodd" d="%s"/>' % (
                    name, number, i, hex_color(colour), paths[i]))
            lighter.append("</g>")
            continue
        # Shapes run dark to light, so only the last ones have anything to dodge.
        first = next((i for i, (_, ratio) in enumerate(shapes) if ratio.max() > 1 + PLAIN), len(shapes))
        for target, title, start, fill in (
                (darker, "Darken", 0, lambda r: np.minimum(r, 1)),
                (lighter, "Lighten", first, lambda r: 1 - 1 / np.maximum(r, 1))):
            if start == len(shapes):
                continue
            target.append('<g id="BL-Picture-%s-%s-%d" clip-path="url(#%s)">' % (title, name, number, clip_id))
            for i in range(start, len(shapes)):
                target.append('<path id="BL-Trace-%s-%s-%d-%d" fill="%s" fill-rule="evenodd" d="%s"/>' % (
                    title, name, number, i, hex_color(fill(shapes[i][1])), paths[i]))
            target.append("</g>")

    if reference is not None:
        return defs, ['<g id="BL-Picture">'] + lighter + ["</g>"] if lighter else []

    lines = []
    for title, mode, content in (("Darken", "multiply", darker), ("Lighten", "color-dodge", lighter)):
        if content:
            lines.append('<g id="BL-Texture-%s" style="mix-blend-mode:%s">' % (title, mode))
            lines += content + ["</g>"]
    if lines:
        lines = ['<g id="BL-Picture">'] + lines + ["</g>"]
    return defs, lines


def safe(name):
    return "".join(c if c.isalnum() else "_" for c in name)


def painted_colours(scene, paint, reference):
    """Each pixel's paint as displayed under the reference light."""
    values = np.zeros(paint.albedo.shape, np.float32)
    used = paint.labels >= 0
    if used.any():
        glow = paint.glow[used] if paint.glow is not None else np.array(
            [s.material.emission for s in paint.surfaces])[paint.labels[used]]
        values[used] = to_display(scene, (paint.albedo[used] * reference + glow).astype(np.float32))
    return values


def differences(scene, paint, levels):
    """Each pixel's colour over its surface's average colour, both as displayed."""
    ratios = np.ones(paint.albedo.shape, np.float32)
    used = paint.labels >= 0
    if not used.any():
        return ratios
    which = paint.labels[used]
    level = np.array([levels[id(s)] for s in paint.surfaces])
    flat = np.array([s.material.albedo * level[i] + s.material.emission for i, s in enumerate(paint.surfaces)])
    detailed = paint.albedo[used] * level[which] + (paint.glow[used] if paint.glow is not None
                                                    else np.array([s.material.emission for s in paint.surfaces])[which])
    shown = to_display(scene, np.vstack((flat, detailed)).astype(np.float32))
    base, seen = shown[:len(flat)][which], shown[len(flat):]
    ratios[used] = (seen + 0.004) / (base + 0.004)
    return ratios


def palette(pixels, colours):
    """A few values that stand for (N, 3) pixels in 0..1, by k-means.

    Values that cover little of the picture still count, so a small red hat is
    not swallowed by a big sky.
    """
    bins, which, counts = np.unique((pixels * 31).round().astype(np.int16), axis=0,
                                    return_inverse=True, return_counts=True)
    sample = np.column_stack([np.bincount(which.ravel(), pixels[:, c]) for c in range(3)]) / counts[:, None]
    weights = counts ** 0.4
    # Start with the commonest, then keep taking the one served worst.
    centres = [sample[np.argmax(counts)]]
    worst = ((sample - centres[0]) ** 2).sum(axis=1)
    while len(centres) < min(colours, len(sample)):
        centres.append(sample[np.argmax(worst * weights)])
        worst = np.minimum(worst, ((sample - centres[-1]) ** 2).sum(axis=1))
    centres = np.array(centres)
    for _ in range(12):
        nearest = np.argmin(((sample[:, None, :] - centres[None]) ** 2).sum(axis=2), axis=1)
        for i in range(len(centres)):
            chosen = nearest == i
            if chosen.any():
                centres[i] = np.average(sample[chosen], axis=0, weights=weights[chosen])
    kept = []
    for centre in centres:
        if all(np.abs(centre - other).max() > SAME for other in kept):
            kept.append(centre)
    return np.array(kept)


def calm(image):
    """A 3x3 median: takes the grain out and leaves edges sharp."""
    padded = np.pad(image.astype(np.float32), ((1, 1), (1, 1), (0, 0)), mode="edge")
    result = np.empty(image.shape, np.float32)
    for top in range(0, image.shape[0], 128):  # in strips, to spare memory
        strip = padded[top:top + 130]
        windows = np.lib.stride_tricks.sliding_window_view(strip, (3, 3), axis=(0, 1))
        result[top:top + windows.shape[0]] = np.median(windows.reshape(windows.shape[:3] + (9,)), axis=3)
    return result


def trace(values, mask, colours):
    """Stacked shapes [(loops, value)] of an image in 0..1, darkest first.

    Each shape also covers every lighter one, so no gap can open between
    neighbours. The first covers the whole object (loops is None).
    """
    values = calm(values)
    centres = palette(values[mask], colours)
    centres = centres[np.argsort(centres.sum(axis=1))]
    nearest = np.argmin(np.stack([((values - c) ** 2).sum(axis=2) for c in centres]), axis=0)
    # Smooth away speckle, and carry each shape a little past the object's edge.
    support = np.stack([cutout.blur(((nearest == i) & mask).astype(np.float32), 0.8) for i in range(len(centres))])
    winner = np.where(support.max(axis=0) > 0.02, np.argmax(support, axis=0), -1)

    used = [i for i in range(len(centres)) if (winner[mask] == i).any()]
    shapes = []
    for position, index in enumerate(used):
        loops = None
        if position:
            field = cutout.blur(np.isin(winner, used[position:]).astype(np.float32), 0.6)
            loops = cutout.outlines(field, TOLERANCE, SPECK, MAX_POINTS)
            if not loops:
                continue
        own = values[mask & (winner == index)].mean(axis=0)
        shapes.append((loops, own))
    return shapes
