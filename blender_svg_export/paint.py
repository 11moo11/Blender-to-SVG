"""Colours that come from textures and nodes, measured from a flat picture.

The same picture is kept for tracing, when textures are wanted as shapes.

The camera's view is rendered with every shader swapped for plain emission of its
own colour: no lights and no shading, just what each material is painted with.
Each surface then gets the average of the pixels it covers.
"""

from dataclasses import dataclass, replace

import bpy
import numpy as np

from .scene import COLOUR_INPUTS
from .studio import Studio

LONG_SIDE = 960  # pixels, for measuring colours
FINE_SIDE = 1600  # and the most, for tracing shapes
SAMPLES = 8  # smooths edges; there is no light to make noise


@dataclass
class Paint:
    """What each pixel is painted with, top row first."""
    surfaces: list  # those that are textured or pictured
    labels: np.ndarray  # which of them each pixel shows, -1 for none
    albedo: np.ndarray
    glow: np.ndarray  # None if nothing gives off light
    alpha: np.ndarray


def apply(context, camera, surfaces, verts, entries, tracing):
    """Give every textured surface its own colour. Returns the Paint for tracing."""
    wanted = [s for s in surfaces if s.material.textured or (tracing and s.material.pictured)]
    if not wanted:
        return None
    # What to stand in the studio: each object instance that shows one of them.
    ids = {id(s) for s in wanted}
    instances = {}
    for face, surface in entries:
        if face.source is not None and id(surface) in ids:
            instances[face.owner] = face.source
    measured = {s.material.name for s in wanted}
    glows = any(s.material.glows for s in wanted)

    long_side = LONG_SIDE
    if tracing:
        long_side = max(LONG_SIDE, min(FINE_SIDE, max(camera.width, camera.height)))
    pictures = [p[::-1] for p in photograph(context, camera, instances.values(), measured, glows, long_side)]
    alpha = pictures[0][..., 3]
    height, width = alpha.shape
    scale = np.array((width / camera.width, height / camera.height))
    labels = np.full((height, width), -1)
    for index, surface in enumerate(wanted):
        if surface.cells:
            labels[raster(verts[np.array(surface.cells)] * scale, width, height)] = index

    colours = averages(pictures, labels, len(wanted))
    spread = {}  # the same material's colour, for surfaces too small to cover a pixel
    for surface, colour in zip(wanted, colours):
        if colour is not None:
            for key in ((surface.owner, surface.material.name), surface.material.name):
                spread.setdefault(key, []).append(colour)

    for surface, colour in zip(wanted, colours):
        if not surface.material.textured:
            continue
        if colour is None:
            nearby = spread.get((surface.owner, surface.material.name)) or spread.get(surface.material.name)
            if nearby is None:
                continue  # never seen: the viewport colour stays
            colour = np.mean(nearby, axis=0)
        emission = colour[1] if glows else surface.material.emission
        surface.material = replace(surface.material, albedo=np.clip(colour[0], 0, 1),
                                   emission=np.maximum(emission, 0))
    if not tracing:
        return None
    straight = [p[..., :3] / np.maximum(alpha, 1e-6)[..., None] for p in pictures]
    return Paint(wanted, labels, straight[0], straight[1] if glows else None, alpha)


def photograph(context, camera, instances, measured, glows, long_side):
    """[paint picture] or [paint picture, glow picture], bottom row first."""
    source = context.scene
    with Studio(context) as studio:
        scene = studio.scene
        lens = studio.keep(bpy.data.cameras, source.camera.data.copy())
        lens.animation_data_clear()
        lens.dof.use_dof = False
        scene.camera = studio.add("svgle_camera", lens, source.camera.matrix_world.copy())

        settings = scene.render
        settings.pixel_aspect_x = source.render.pixel_aspect_x
        settings.pixel_aspect_y = source.render.pixel_aspect_y
        scale = long_side / max(source.render.resolution_x, source.render.resolution_y)
        width = max(8, round(source.render.resolution_x * scale))
        height = max(8, round(source.render.resolution_y * scale))
        scene.cycles.samples = SAMPLES
        scene.cycles.max_bounces = 0
        scene.cycles.pixel_filter_type = "BOX"

        clear = studio.clear_material()
        slots = []  # (slot, original material)
        for number, (mesh, color, matrix) in enumerate(instances):
            twin = studio.add("svgle_%d" % number, mesh, matrix)
            twin.color = color
            for slot in twin.material_slots:
                original = slot.material
                slot.link = "OBJECT"
                slot.material = clear
                if original is not None and original.name in measured:
                    slots.append((slot, original))

        pictures = []
        for glow in (False, True)[:2 if glows else 1]:
            flats = {}
            for slot, original in slots:
                if original.name not in flats:
                    flats[original.name] = flatten(studio, original, glow)
                slot.material = flats[original.name]
            pictures.append(studio.photograph(width, height))
    return pictures


def flatten(studio, material, glow):
    """A copy whose shaders only emit their paint (or, with `glow`, their own light)."""
    copy = studio.keep(bpy.data.materials, material.copy())
    groups = {}

    def rewire(tree):
        for node in list(tree.nodes):
            if node.type == "GROUP" and node.node_tree:
                name = node.node_tree.name
                if name not in groups:
                    groups[name] = studio.keep(bpy.data.node_groups, node.node_tree.copy())
                    rewire(groups[name])
                node.node_tree = groups[name]
            elif node.type in COLOUR_INPUTS:
                swap(tree, node, glow)

    rewire(copy.node_tree)
    return copy


def swap(tree, node, glow):
    """Replace one shader with an emission shader."""
    flat = tree.nodes.new("ShaderNodeEmission")
    colour = strength = None
    if node.type == "EMISSION":
        if glow:
            colour, strength = node.inputs["Color"], node.inputs["Strength"]
    elif not glow:
        colour = node.inputs[COLOUR_INPUTS[node.type]]
    elif node.type == "BSDF_PRINCIPLED":
        colour, strength = node.inputs["Emission Color"], node.inputs["Emission Strength"]

    def feed(socket, into):
        if socket.is_linked:
            tree.links.new(socket.links[0].from_socket, into)
        else:
            into.default_value = socket.default_value

    if colour is None:
        flat.inputs["Color"].default_value = (0, 0, 0, 1)
    else:
        feed(colour, flat.inputs["Color"])
    if strength is not None:
        feed(strength, flat.inputs["Strength"])
    result = flat
    if node.type == "BSDF_PRINCIPLED" and (node.inputs["Alpha"].is_linked or node.inputs["Alpha"].default_value < 1):
        result = tree.nodes.new("ShaderNodeMixShader")
        clear = tree.nodes.new("ShaderNodeBsdfTransparent")
        feed(node.inputs["Alpha"], result.inputs[0])
        tree.links.new(clear.outputs[0], result.inputs[1])
        tree.links.new(flat.outputs[0], result.inputs[2])
    for link in list(node.outputs[0].links):
        tree.links.new(result.outputs[0], link.to_socket)
    tree.nodes.remove(node)


def raster(corners, width, height):
    """Which pixels lie in any of the (N, 3, 2) triangles."""
    mask = np.zeros((height, width), dtype=bool)
    for a, b, c in corners:
        x0, y0 = np.floor(np.minimum(np.minimum(a, b), c) - 0.5).astype(int)
        x1, y1 = np.ceil(np.maximum(np.maximum(a, b), c) - 0.5).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, width - 1), min(y1, height - 1)
        if x1 < x0 or y1 < y0:
            continue
        if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) < 0:
            b, c = c, b
        x, y = np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1)[:, None] + 0.5
        inside = True
        for p, q in ((a, b), (b, c), (c, a)):
            inside = inside & ((q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]) >= -1e-9)
        mask[y0:y1 + 1, x0:x1 + 1] |= inside
    return mask


def averages(pictures, found, count):
    """For each surface, (paint, glow) averaged over its pixels, or None."""
    height, width = found.shape
    alpha = pictures[0][..., 3]
    padded = np.pad(found, 1, mode="edge")
    inner = np.ones(found.shape, dtype=bool)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            inner &= padded[1 + dy:height + 1 + dy, 1 + dx:width + 1 + dx] == found
    results = [None] * count
    # Pixels well inside a surface are trusted first; thin surfaces take what they have.
    for usable in ((found >= 0) & inner & (alpha > 0.99), (found >= 0) & (alpha > 0.5)):
        which = found[usable]
        weight = np.bincount(which, alpha[usable], count)
        sums = [np.column_stack([np.bincount(which, picture[..., c][usable], count) for c in range(3)])
                for picture in pictures]
        for i in np.nonzero(weight)[0]:
            if results[i] is None:
                colours = [s[i] / weight[i] for s in sums]
                results[i] = np.array(colours + [np.zeros(3)] * (2 - len(colours)))
    return results
