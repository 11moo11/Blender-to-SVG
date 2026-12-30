"""Textures and pictures traced into colour shapes, on a layer of their own.

Flat colours and light layers cannot show what is painted on a surface. Each
textured object is rendered as it looks, lighting and all, sorted into a few
colours, and each colour traced as a shape, with a gradient where it shades off.
The layer sits on top; hiding it leaves the flat drawing underneath.
"""

import numpy as np

from . import bounce, cutout, geometry, gradient

LONG_SIDE = 1600  # the most pixels of render that are traced
SAMPLES = 40  # denoised and sorted into a few colours, so it need not be clean
FEWEST = 30  # pixels below which an object is left to its flat colour
SAME = 7 / 255  # colours closer than this are one colour
SPECK = 30.0  # smallest island or hole, in pixels of the render
TOLERANCE = 0.8  # how far an outline may stray, in pixels of the render
MAX_POINTS = 20000  # per colour
FIT_PIXELS = 1500  # per shape, for its gradient


def render_width(scene, camera):
    scale = min(1.0, LONG_SIDE / max(camera.width, camera.height))
    return max(8, int(round(camera.width * scale)))


def layer(scene, camera, surfaces, verts, colours, solid, bounced, prefix, hex_color, path_data, gradient_def):
    """(defs, lines) for the picture layer, or two empty lists."""
    groups = {}
    for surface in surfaces:
        if surface.material.pictured and surface.cells:
            groups.setdefault((surface.owner, surface.material.name), []).append(surface)
    if not groups:
        return [], []

    image = bounce.render(scene, render_width(scene, camera), reflected=bounced, samples=SAMPLES)
    height, width = image.shape[:2]
    scale = np.array((camera.width / width, camera.height / height))

    defs, lines = [], []
    for number, members in enumerate(groups.values()):
        triangles = [t for surface in members for t in surface.cells]
        mask = raster(verts[np.array(triangles)] / scale, width, height)
        if mask.sum() < FEWEST:
            continue
        clip = geometry.outline(verts, triangles)
        if not clip:
            continue
        rows, cols = np.nonzero(mask)
        top, left = max(rows.min() - 4, 0), max(cols.min() - 4, 0)
        window = (slice(top, rows.max() + 5), slice(left, cols.max() + 5))
        shapes = trace(calm(image[window]), mask[window], colours, solid)

        name = "%s%d" % (prefix, number)
        object_name = members[0].object_name
        defs.append('<clipPath id="%s"><path clip-rule="evenodd" d="%s"/></clipPath>' % (name, path_data(clip)))
        lines.append('<g id="BL-Picture-%s-%d" clip-path="url(#%s)">' % (safe(object_name), number, name))
        for index, (loops, colour, fitted, stops) in enumerate(shapes):
            fill = hex_color(colour)
            if fitted is not None:
                offset = np.array((left, top))
                (kind, x1, y1, x2, y2), dark = fitted
                start, end = (np.array((x1, y1)) + offset) * scale, (np.array((x2, y2)) + offset) * scale
                gradient_name = "%sg%d" % (name, index)
                defs.append(gradient_def(gradient_name, ((kind, *start, *end), dark), stops))
                fill = "url(#%s)" % gradient_name
            placed = [(loop + (left, top)) * scale for loop in loops] if loops else clip
            lines.append('<path id="BL-Trace-%s-%d-%d" fill="%s" fill-rule="evenodd" d="%s"/>' % (
                safe(object_name), number, index, fill, path_data(placed)))
        lines.append("</g>")
    if lines:
        lines = ['<g id="BL-Picture">'] + lines + ["</g>"]
    return defs, lines


def safe(name):
    return "".join(c if c.isalnum() else "_" for c in name)


def raster(corners, width, height):
    """Which pixels lie in any of the (N, 3, 2) triangles."""
    mask = np.zeros((height, width), dtype=bool)
    for a, b, c in corners:
        x0, y0 = np.floor(np.minimum(np.minimum(a, b), c) - 0.5).astype(int)
        x1, y1 = np.ceil(np.maximum(np.maximum(a, b), c) - 0.5).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, width - 1), min(y1, height - 1)
        if x1 < x0 or y1 < y0:
            continue
        x, y = np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1)[:, None] + 0.5
        inside = True
        for p, q in ((a, b), (b, c), (c, a)):
            inside = inside & ((q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]) >= -1e-9)
        if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) < 0:  # wound the other way
            inside = True
            for p, q in ((a, b), (b, c), (c, a)):
                inside = inside & ((q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]) <= 1e-9)
        mask[y0:y1 + 1, x0:x1 + 1] |= inside
    return mask


def calm(image):
    """A 5x5 median: takes the grain out and leaves edges sharp."""
    padded = np.pad(image.astype(np.float32), ((2, 2), (2, 2), (0, 0)), mode="edge")
    result = np.empty(image.shape, np.float32)
    for top in range(0, image.shape[0], 128):  # in strips, to spare memory
        strip = padded[top:top + 132]
        windows = np.lib.stride_tricks.sliding_window_view(strip, (5, 5), axis=(0, 1))
        result[top:top + windows.shape[0]] = np.median(windows.reshape(windows.shape[:3] + (25,)), axis=3)
    return result


def palette(pixels, colours):
    """A few colours that stand for (N, 3) pixels, by k-means.

    Colours that cover little of the picture still count, so a small red hat is
    not swallowed by a big sky.
    """
    bins, which, counts = np.unique((pixels * 31).round().astype(np.int16), axis=0,
                                    return_inverse=True, return_counts=True)
    sample = np.column_stack([np.bincount(which.ravel(), pixels[:, c]) for c in range(3)]) / counts[:, None]
    weights = counts ** 0.4
    # Start with the commonest colour, then keep taking the one served worst.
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


def trace(image, mask, colours, solid):
    """Stacked shapes [(loops, colour, gradient or None, stops)], bottom first.

    Each shape also covers everything drawn after it, so no gap can open between
    neighbours. The bottom one covers the whole object (loops is None).
    """
    centres = palette(image[mask], colours)
    distance = np.stack([((image - c) ** 2).sum(axis=2) for c in centres])
    nearest = np.argmin(distance, axis=0)
    # Smooth away speckle, and carry each colour a little past the object's edge.
    support = np.stack([cutout.blur(((nearest == i) & mask).astype(np.float32), 1.0) for i in range(len(centres))])
    winner = np.where(support.max(axis=0) > 0.02, np.argmax(support, axis=0), -1)

    areas = np.bincount(winner[mask & (winner >= 0)], minlength=len(centres))
    order = [i for i in np.argsort(-areas) if areas[i] > 0]
    shapes = []
    for position, index in enumerate(order):
        own = mask & (winner == index)
        if position == 0:
            loops = None
        else:
            covered = np.isin(winner, order[position:])
            field = cutout.blur(covered.astype(np.float32), 0.7)
            loops = cutout.outlines(field, TOLERANCE, SPECK, MAX_POINTS)
            if not loops:
                continue
        rows, cols = np.nonzero(own)
        step = max(1, len(rows) // FIT_PIXELS)
        rows, cols = rows[::step], cols[::step]
        values = image[rows, cols]
        colour = values.mean(axis=0)
        fitted = stops = None
        spread = float(((values - colour) ** 2).mean())
        if not solid and len(rows) >= FEWEST and spread > (3 / 255) ** 2:
            samples = np.column_stack((cols + 0.5, rows + 0.5))
            weights = np.ones(len(rows))
            fitted, error = gradient.fit_linear(samples, values @ gradient.LUMINANCE, weights, smooth=50)
            # Only worth a gradient if the shading really runs one way.
            if error < 0.6 * float(np.var(values @ gradient.LUMINANCE)):
                stops = gradient.stops_for(fitted, samples, values, weights, smooth=50)
            else:
                fitted = None
        shapes.append((loops, colour, fitted, stops))
    return shapes
