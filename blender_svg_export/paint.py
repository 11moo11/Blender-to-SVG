"""Colours that come from textures and nodes, measured from a flat picture.

The camera's view is rendered with every shader swapped for plain emission of its
own colour: no lights and no shading, just what each material is painted with.
Each surface then gets the average of the pixels it covers.
"""

from dataclasses import replace

import bpy
import numpy as np

from .scene import COLOUR_INPUTS
from .studio import Studio

LONG_SIDE = 960  # pixels
SAMPLES = 8  # smooths edges; there is no light to make noise


def apply(context, camera, surfaces, view, entries, warnings):
    """Give every textured surface its own colour."""
    wanted = [s for s in surfaces if s.material.textured]
    if not wanted:
        return
    # What to stand in the studio: each object instance that shows a textured surface.
    ids = {id(s): i for i, s in enumerate(wanted)}
    instances = {}
    for face, surface in entries:
        if face.source is not None and id(surface) in ids:
            instances[face.owner] = face.source
    measured = {s.material.name for s in wanted}
    glows = any(s.material.glows for s in wanted)

    pictures = photograph(context, camera, instances.values(), measured, glows)
    height, width = pictures[0].shape[:2]
    found = surface_pixels(camera, view, entries, ids, pictures[0][..., 3] > 0.5)

    colours = averages(pictures, found, len(wanted))
    spread = {}  # the same material's colour, for surfaces too small to cover a pixel
    for surface, colour in zip(wanted, colours):
        if colour is not None:
            for key in ((surface.owner, surface.material.name), surface.material.name):
                spread.setdefault(key, []).append(colour)

    for surface, colour in zip(wanted, colours):
        if colour is None:
            nearby = spread.get((surface.owner, surface.material.name)) or spread.get(surface.material.name)
            if nearby is None:
                continue  # never seen: the viewport colour stays
            colour = np.mean(nearby, axis=0)
        emission = colour[1] if glows else surface.material.emission
        surface.material = replace(surface.material, albedo=np.clip(colour[0], 0, 1),
                                   emission=np.maximum(emission, 0))


def photograph(context, camera, instances, measured, glows):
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
        scale = LONG_SIDE / max(source.render.resolution_x, source.render.resolution_y)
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
    for link in list(node.outputs[0].links):
        tree.links.new(flat.outputs[0], link.to_socket)
    tree.nodes.remove(node)


def surface_pixels(camera, view, entries, ids, covered):
    """Which wanted surface each pixel shows (-1 for none), bottom row first."""
    height, width = covered.shape
    rows, cols = np.nonzero(covered)
    # The camera counts from the top of the frame.
    positions = np.column_stack(((cols + 0.5) * camera.width / width,
                                 (height - rows - 0.5) * camera.height / height))
    found = np.full((height, width), -1)
    origins, directions = camera.rays(positions)
    for row, col, origin, direction in zip(rows.tolist(), cols.tolist(), origins.tolist(), directions.tolist()):
        index = view.ray_cast(origin, direction)[2]
        if index is not None:
            found[row, col] = ids.get(id(entries[index][1]), -1)
    return found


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
