"""See-through materials: find their solid parts and cut the object to that shape.

A flat object with a see-through material is rendered by itself, straight on.
That shows where it is solid and what colour it is, however its shader is wired.
The solid parts are traced into outlines and handed on as ordinary faces, so
visibility, shadows and lighting need nothing special.
"""

import math
import os
import tempfile

import bpy
import numpy as np
from mathutils import Matrix, Vector

from . import geometry
from .scene import Face, Material

SOLID = 0.5  # alpha from which a spot counts as solid
SPECK = 12.0  # smallest island or hole kept, in square pixels of the export
TOLERANCE = 0.7  # how far an outline may stray, in pixels of the export
SOFT = 0.12  # share of half-solid pixels from which edges are smoothed
SAMPLES = 64
MAX_POINTS = 2000  # per object, so a grainy texture cannot stall the export
SPECULAR = 0.04  # what a Principled shader adds to its colour under plain white light


def apply(context, camera, faces, copies, warnings):
    """Replace the faces of see-through objects with the outlines of their solid parts.

    `copies` holds the meshes kept for this; they are removed here.
    """
    try:
        return replaced(context, camera, faces, warnings)
    finally:
        for mesh, _ in copies.values():
            bpy.data.meshes.remove(mesh)


def replaced(context, camera, faces, warnings):
    groups = {}
    for face in faces:
        if face.material.see_through:
            groups.setdefault((face.owner, face.material.name), []).append(face)
    if not groups:
        return faces

    result = [f for f in faces if not f.material.see_through]
    traced = {}  # instances of one object are traced once
    for (_, material_name), group in groups.items():
        mesh = group[0].source[0]
        key = (mesh.name, material_name)
        if key not in traced:
            same = [g for (_, name), g in groups.items() if name == material_name and g[0].source[0] == mesh]
            traced[key] = trace_object(context, camera, same, warnings)
        if traced[key] is None:  # not something that can be cut out: leave it as it is
            result.extend(group)
        else:
            result.extend(rebuilt(group, *traced[key]))
    return result


def rebuilt(group, points, triangles, material):
    """Faces for one instance from outlines kept in the object's own space."""
    first = group[0]
    matrix = first.source[2]
    world = [matrix @ p for p in points]
    faces = []
    for triangle in triangles:
        corners = [world[i] for i in triangle]
        cross = (corners[1] - corners[0]).cross(corners[2] - corners[0])
        if cross.length < 1e-12:
            continue
        if cross.dot(first.normal) < 0:
            triangle = triangle[::-1]
            corners = corners[::-1]
        keys = [frozenset((("cut", a), ("cut", b))) for a, b in zip(triangle, triangle[1:] + triangle[:1])]
        faces.append(Face(first.object_name, first.owner, material, corners, first.normal.copy(), keys,
                          first.draws, first.casts))
    return faces


def trace_object(context, camera, instances, warnings):
    """(points in object space, triangles, material) for the solid parts, or None.

    No triangles means there is nothing solid enough to show.
    """
    group = instances[0]
    name, material = group[0].object_name, group[0].material
    mesh, color, matrix = group[0].source
    points = np.array([p for f in group for p in f.points], float)
    frame = plane_frame(camera, group, points)
    if frame is None:
        warnings.add("'%s' is see-through but not flat, so it was exported as solid" % name)
        return None
    centre, u, v, n = frame
    local = points - centre
    a, b = local @ u, local @ v
    spans = np.array((np.ptp(a), np.ptp(b))) * 1.02
    if spans.min() <= 1e-9:
        return None
    centre = centre + u * (a.max() + a.min()) / 2 + v * (b.max() + b.min()) / 2

    # Enough pixels for the largest instance as the export will show it.
    on_screen = 16.0
    for other in instances:
        shown = camera.polygon(other[0].points + other[-1].points)
        if shown is not None:
            moved = other[0].source[2] @ matrix.inverted_safe()
            corners = [moved @ Vector(centre + u * spans[0] * i / 2 + v * spans[1] * j / 2)
                       for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            quad = camera.polygon(corners)
            if quad is not None:
                sides = np.linalg.norm(quad - np.roll(quad, 1, axis=0), axis=1)
                on_screen = max(on_screen, float(sides.max()))
    long_side = int(np.clip(on_screen * 1.5, 128, 1536))
    width, height = np.maximum((spans / spans.max() * long_side).round().astype(int), 8)
    per_pixel = max(on_screen / long_side, 1e-3)  # export pixels per traced pixel

    white, black = render(context, mesh, color, matrix, material.name, centre, u, v, n, spans, width, height)
    alpha = np.clip(white[..., 3], 0, 1)
    solid = alpha >= SOLID
    partly = (alpha > 0.15) & (alpha < 0.85)
    soft = partly.sum() > SOFT * max((alpha > 0.15).sum(), 1)
    # Half-solid areas come out of the renderer as noise: smooth them to a clean edge.
    shape = blur(alpha, long_side / 250) if soft else alpha
    loops = outlines(shape, TOLERANCE / per_pixel, SPECK / per_pixel ** 2)
    if not loops or not solid.any():
        warnings.add("'%s' is almost entirely see-through, so it was left out" % name)
        return [], [], material
    if soft:
        warnings.add("'%s' is partly see-through: what is over half solid was kept, the rest dropped" % name)

    weight = alpha[solid].sum()
    emission = black[..., :3][solid].sum(axis=0) / max(black[..., 3][solid].sum(), 1e-9)
    albedo = white[..., :3][solid].sum(axis=0) / weight - emission
    if material.glossy:
        albedo = albedo - SPECULAR
    cut = Material(material.name, np.clip(albedo, 0, 1), np.maximum(emission, 0))

    verts, triangles = geometry.arrangement(loops, [])
    if not triangles:
        return [], [], cut
    middles = verts[np.array(triangles)].mean(axis=1)
    keep = geometry.inside(middles, loops)
    triangles = [list(t) for t, inside in zip(triangles, keep) if inside]

    back = matrix.inverted_safe()
    across = (verts[:, 0] / width - 0.5) * spans[0]
    up = (verts[:, 1] / height - 0.5) * spans[1]
    placed = [back @ Vector(centre + u * x + v * y) for x, y in zip(across, up)]
    return placed, triangles, cut


def plane_frame(camera, faces, points):
    """(centre, right, up, normal toward the camera) if the faces lie in one plane."""
    centre = points.mean(axis=0)
    first = np.array(faces[0].normal)
    normal = sum((np.array(f.normal) * (1 if np.dot(f.normal, first) >= 0 else -1) for f in faces), np.zeros(3))
    length = np.linalg.norm(normal)
    if length < 1e-9:
        return None
    normal /= length
    size = np.ptp(points, axis=0).max()
    if np.abs((points - centre) @ normal).max() > size * 0.002:
        return None
    screen = camera.polygon(faces[0].points)
    if screen is not None:
        origin, _ = camera.rays([screen.mean(axis=0)])
        if np.dot(origin[0] - centre, normal) < 0:
            normal = -normal
    # Line the picture up with an edge, so straight sides trace as straight.
    edges = [b - a for a, b in zip(faces[0].points, faces[0].points[1:] + faces[0].points[:1])]
    right = np.array(max(edges, key=lambda e: e.length))
    right -= normal * (right @ normal)
    right /= np.linalg.norm(right)
    return centre, right, np.cross(normal, right), normal


def render(context, mesh, color, matrix, material_name, centre, u, v, n, spans, width, height):
    """The object seen straight on, under plain white light and in the dark.

    Returns two (height, width, 4) arrays of linear, premultiplied colour, bottom
    row first. Everything made for this is removed again.
    """
    made = []  # (collection, data-block), removed in reverse

    def keep(collection, block):
        made.append((collection, block))
        return block

    try:
        scene = keep(bpy.data.scenes, bpy.data.scenes.new("svgle_cutout"))
        scene.frame_set(context.scene.frame_current)

        twin = keep(bpy.data.objects, bpy.data.objects.new("svgle_cutout", mesh))
        twin.matrix_world = matrix
        twin.color = color
        scene.collection.objects.link(twin)

        # Any other material on the object is made invisible.
        nothing = None
        for slot in twin.material_slots:
            if slot.material is not None and slot.material.name != material_name:
                if nothing is None:
                    nothing = keep(bpy.data.materials, clear_material())
                slot.link = "OBJECT"
                slot.material = nothing

        lens = keep(bpy.data.cameras, bpy.data.cameras.new("svgle_cutout"))
        lens.type = "ORTHO"
        lens.ortho_scale = float(spans.max())
        distance = float(spans.max()) * 2 + 1
        lens.clip_start, lens.clip_end = distance * 0.01, distance * 3
        eye = keep(bpy.data.objects, bpy.data.objects.new("svgle_cutout", lens))
        place = Matrix((u, v, n)).transposed().to_4x4()
        place.translation = Vector(centre + n * distance)
        eye.matrix_world = place
        scene.collection.objects.link(eye)
        scene.camera = eye

        world = keep(bpy.data.worlds, bpy.data.worlds.new("svgle_cutout"))
        world.use_nodes = True
        nodes = world.node_tree.nodes
        nodes.clear()
        light = nodes.new("ShaderNodeBackground")
        light.inputs["Color"].default_value = (1, 1, 1, 1)
        output = nodes.new("ShaderNodeOutputWorld")
        world.node_tree.links.new(light.outputs[0], output.inputs["Surface"])
        scene.world = world

        render_settings = scene.render
        render_settings.engine = "CYCLES"
        scene.cycles.use_denoising = False
        scene.cycles.use_adaptive_sampling = False
        scene.cycles.max_bounces = 1
        scene.cycles.transparent_max_bounces = 32
        scene.cycles.film_transparent_glass = True
        scene.cycles.filter_width = 0.8
        render_settings.film_transparent = True
        render_settings.resolution_x, render_settings.resolution_y = int(width), int(height)
        render_settings.resolution_percentage = 100
        render_settings.use_compositing = render_settings.use_sequencer = False
        settings = render_settings.image_settings
        if hasattr(settings, "media_type"):
            settings.media_type = "IMAGE"
        settings.file_format = "OPEN_EXR"
        settings.color_mode, settings.color_depth = "RGBA", "32"

        with tempfile.TemporaryDirectory() as folder:
            results = []
            for index, strength in enumerate((1.0, 0.0)):
                light.inputs["Strength"].default_value = strength
                scene.cycles.samples = SAMPLES if strength else 8
                render_settings.filepath = os.path.join(folder, "cut%d.exr" % index)
                bpy.ops.render.render(write_still=True, scene=scene.name)
                image = bpy.data.images.load(render_settings.filepath)
                pixels = np.empty(int(width) * int(height) * 4, np.float32)
                image.pixels.foreach_get(pixels)
                bpy.data.images.remove(image)
                results.append(pixels.reshape(int(height), int(width), 4))
        return results
    finally:
        for collection, block in reversed(made):
            collection.remove(block)


def clear_material():
    material = bpy.data.materials.new("svgle_clear")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    shader = nodes.new("ShaderNodeBsdfTransparent")
    output = nodes.new("ShaderNodeOutputMaterial")
    material.node_tree.links.new(shader.outputs[0], output.inputs["Surface"])
    return material


def blur(picture, sigma):
    """A Gaussian blur."""
    reach = int(math.ceil(sigma * 2.5))
    weights = np.exp(-0.5 * (np.arange(-reach, reach + 1) / sigma) ** 2)
    weights /= weights.sum()
    for axis in (0, 1):
        widths = [(reach, reach) if i == axis else (0, 0) for i in (0, 1)]
        padded = np.pad(picture, widths, mode="edge")
        size = picture.shape[axis]
        picture = sum(w * np.take(padded, range(i, i + size), axis=axis) for i, w in enumerate(weights))
    return picture


def outlines(alpha, tolerance, speck):
    """Closed outlines, in pixels, around the solid parts of an alpha picture."""
    loops = contours(np.pad(alpha, 1), SOLID)
    while True:
        kept = []
        for loop in loops:
            if abs(geometry.signed_area(loop)) < speck:
                continue
            simple = reduce_loop(loop, tolerance)
            if len(simple) >= 3:
                kept.append(simple - 0.5)  # from padded pixel centres to picture corners
        if sum(len(loop) for loop in kept) <= MAX_POINTS:
            return kept
        tolerance, speck = tolerance * 1.4, speck * 1.8


def contours(field, level):
    """Where a picture crosses a level, as loops of (x, y), by marching squares."""
    above = field >= level
    # Crossings lie on the grid's edges: number the level ones, then the upright ones.
    rows, cols = field.shape
    across = np.arange(rows * (cols - 1)).reshape(rows, cols - 1)
    upright = np.arange((rows - 1) * cols).reshape(rows - 1, cols) + across.size
    points = np.zeros((across.size + upright.size, 2))

    def between(first, second):
        difference = second - first
        return np.clip((level - first) / np.where(difference == 0, 1, difference), 0.001, 0.999)

    y, x = np.indices((rows, cols - 1))
    points[:across.size, 0] = (x + between(field[:, :-1], field[:, 1:])).ravel()
    points[:across.size, 1] = y.ravel()
    y, x = np.indices((rows - 1, cols))
    points[across.size:, 0] = x.ravel()
    points[across.size:, 1] = (y + between(field[:-1], field[1:])).ravel()

    case = (above[:-1, :-1] * 1 + above[:-1, 1:] * 2 + above[1:, 1:] * 4 + above[1:, :-1] * 8)
    sides = (across[:-1], upright[:, 1:], across[1:], upright[:, :-1])  # bottom, right, top, left
    pairs = {1: [(3, 0)], 2: [(0, 1)], 3: [(3, 1)], 4: [(1, 2)], 5: [(3, 0), (1, 2)], 6: [(0, 2)],
             7: [(3, 2)], 8: [(2, 3)], 9: [(2, 0)], 10: [(0, 1), (2, 3)], 11: [(2, 1)], 12: [(1, 3)],
             13: [(1, 0)], 14: [(0, 3)]}
    links = {}
    for value, joins in pairs.items():
        where = case == value
        for first, second in joins:
            for a, b in zip(sides[first][where].tolist(), sides[second][where].tolist()):
                links.setdefault(a, []).append(b)
                links.setdefault(b, []).append(a)

    loops, seen = [], set()
    for start in links:
        if start in seen:
            continue
        loop, previous, current = [], None, start
        while current not in seen:
            seen.add(current)
            loop.append(current)
            options = links[current]
            previous, current = current, options[0] if options[0] != previous else options[-1]
        if len(loop) >= 3:
            loops.append(points[loop])
    return loops


def reduce_loop(loop, tolerance):
    """Douglas-Peucker on a closed outline."""
    far = int(np.argmax(((loop - loop[0]) ** 2).sum(axis=1)))
    closed = np.vstack((loop, loop[:1]))
    keep = np.zeros(len(closed), dtype=bool)
    keep[[0, far, len(loop)]] = True
    stack = [(0, far), (far, len(loop))]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        start, end = closed[first], closed[last]
        edge = end - start
        offset = closed[first + 1:last] - start
        length = np.hypot(*edge)
        if length > 1e-9:
            distance = np.abs(edge[0] * offset[:, 1] - edge[1] * offset[:, 0]) / length
        else:
            distance = np.hypot(offset[:, 0], offset[:, 1])
        worst = int(np.argmax(distance))
        if distance[worst] > tolerance:
            middle = first + 1 + worst
            keep[middle] = True
            stack += [(first, middle), (middle, last)]
    return closed[keep][:-1]
