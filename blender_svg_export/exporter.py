"""Turn the active camera view into layered SVG."""

import base64
import functools
import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field, replace
from xml.sax.saxutils import escape

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import barycentric_transform

from . import bounce, cutout, geometry, gradient, paint, picture
from .scene import collect_faces, collect_lights, to_display, world_radiance

MIN_REGION_AREA = 0.3  # square pixels
MAX_SAMPLES = 900
SMALL_AREA = 2500  # square pixels; smaller regions get a quicker fit
FLAT_SMALL = 5 / 255  # colour change treated as flat in a small region
FLAT_LARGE = 1.5 / 255
FACETED = 8  # an object with more visible planes than this is a curved or detailed model
REFERENCE_LIGHT = 98  # percentile of the frame's light at which paint shows its own colour
DARKEST_PAINT = 0.05  # reflectance used to work out light on a channel darker than this
FORM_TOLERANCE = 7 / 255  # how far one gradient may stray on a curve before contours are drawn
BAND_STEP = 4 / 255  # change in light from one contour to the next
MOST_BANDS = 40
FORM_PIXELS = 60000  # the finest grid the light on one curve is worked out on
TERMINATOR = 0.12  # a curve facing a lamp less than this counts as its shadow side
SMOOTH_STOPS = 8.0  # stop smoothing for a single gradient on a curve


LUMINANCE = np.array((0.2126, 0.7152, 0.0722))


class ExportError(Exception):
    pass


@dataclass
class Surface:
    """All faces of one object instance that share a material and a plane."""
    object_name: str
    owner: int
    material: object
    normal: Vector  # flipped to face the camera
    offset: float
    faces: list = field(default_factory=list)
    cells: list = field(default_factory=list)
    faceted: bool = False
    # A smooth-shaded region is one surface even though it is not one plane.
    smooth: bool = False
    normals: list = field(default_factory=list)  # per face, per corner, toward the camera
    tree: object = None
    seen: set = None  # ids of the faces the camera can see
    reach: float = 0.0  # how far off a curve rays towards the sky start


def build_camera(context, depsgraph):
    scene = context.scene
    camera = scene.camera
    if camera is None:
        raise ExportError("The scene has no active camera")
    if camera.data.type == "PANO":
        raise ExportError("Panoramic cameras are not supported")
    render = scene.render
    width = render.resolution_x * render.resolution_percentage // 100
    height = render.resolution_y * render.resolution_percentage // 100
    evaluated = camera.evaluated_get(depsgraph)
    projection = evaluated.calc_matrix_camera(
        depsgraph, x=width, y=height, scale_x=render.pixel_aspect_x, scale_y=render.pixel_aspect_y)
    view = evaluated.matrix_world.normalized().inverted()
    return geometry.Camera(projection @ view, width, height)


def smooth_groups(faces):
    """{id(face): group number} for curved faces that shade into one another."""
    curved = [f for f in faces if f.draws and f.normals]
    parent = list(range(len(curved)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def at(face, point):
        return min(zip(face.points, face.normals), key=lambda pair: (pair[0] - point).length_squared)[1]

    edges = {}
    for i, face in enumerate(curved):
        for j, key in enumerate(face.edge_keys):
            a, b = face.points[j], face.points[(j + 1) % len(face.points)]
            others = edges.setdefault((face.owner, face.material.name, key), [])
            for other in others:
                if (face.stray or curved[other].stray
                        or all(at(curved[other], p).dot(at(face, p)) > 0.9999 for p in (a, b))):
                    parent[root(i)] = root(other)
            others.append(i)
    return {id(face): root(i) for i, face in enumerate(curved)}


def build_surfaces(camera, faces):
    """Project the drawable faces and group them by plane, or by smooth region."""
    surfaces, polygons, entries = {}, [], []
    groups = smooth_groups(faces)
    for face in faces:
        if not face.draws:
            continue
        polygon = camera.polygon(face.points)
        if polygon is None or abs(geometry.signed_area(polygon)) < 0.05:
            continue
        centre = sum(face.points, Vector()) / len(face.points)
        screen = polygon.mean(axis=0)
        origin, _ = camera.rays([screen])
        normal = face.normal.copy()
        away = normal.dot(Vector(origin[0]) - centre) < 0
        if away:
            normal.negate()
        offset = normal.dot(centre)
        if face.normals:
            key = (face.owner, face.material.name, "smooth", groups[id(face)])
        else:
            key = (face.owner, face.material.name, tuple(round(c, 3) for c in normal), round(offset, 3))
        if key not in surfaces:
            surfaces[key] = Surface(face.object_name, face.owner, face.material, normal, offset,
                                    smooth=bool(face.normals))
        surface = surfaces[key]
        surface.faces.append(face)
        if face.normals:
            surface.normals.append([-n if away else n for n in face.normals])
        polygons.append(polygon)
        entries.append((face, surface))
    for surface in surfaces.values():
        if surface.smooth:
            surface.tree = face_tree(surface.faces)
            points = np.array([p for f in surface.faces for p in f.points])
            edge = np.median([(f.points[1] - f.points[0]).length for f in surface.faces])
            surface.reach = float(min(0.03 * np.ptp(points, axis=0).max(), 2 * edge))
    return list(surfaces.values()), polygons, entries


def locate(camera, surface, pixels):
    """World points and shading normals (N, 3) seen at screen positions on a surface."""
    if not surface.smooth:
        points, _ = camera.on_plane(pixels, surface.normal, surface.offset)
        return points, np.tile(np.array(surface.normal), (len(points), 1))
    pixels = np.asarray(pixels, float).reshape(-1, 2)
    origins, directions = camera.rays(pixels)
    points, normals = np.zeros((len(pixels), 3)), np.zeros((len(pixels), 3))
    found = np.zeros(len(pixels), dtype=bool)
    for i, (origin, direction) in enumerate(zip(origins.tolist(), directions.tolist())):
        location, _, index, _ = surface.tree.ray_cast(origin, direction)
        if index is None:
            continue
        a, b, c = surface.faces[index].points
        na, nb, nc = surface.normals[index]
        normal = barycentric_transform(location, a, b, c, na, nb, nc)
        points[i], normals[i], found[i] = location, normal.normalized(), True
    if not found.all():
        # A pixel on the very outline can miss: borrow from the nearest that hit.
        if found.any():
            known = np.nonzero(found)[0]
            for i in np.nonzero(~found)[0]:
                j = known[int(np.argmin(((pixels[known] - pixels[i]) ** 2).sum(axis=1)))]
                points[i], normals[i] = points[j], normals[j]
        else:
            face = surface.faces[0]
            points[:] = sum(face.points, Vector()) / len(face.points)
            normals[:] = surface.normal
    return points, normals


def on_curve(surface, point):
    """A point on a facet, raised onto the curve the facet stands for.

    This is how Cycles stops a smooth shape shading itself. Shadow rays can then
    count everything they hit, however close.
    """
    _, _, index, _ = surface.tree.find_nearest(point)
    corners = surface.faces[index].points
    weights = barycentric_transform(point, *corners, Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))
    raised = point.copy()
    for weight, corner, normal in zip(weights, corners, surface.normals[index]):
        raised += normal * (min(max(weight, 0), 1) * max((corner - point).dot(normal), 0))
    return raised


def blocked(surface, light, tree, point, normal):
    """Whether something stands between a surface point and a light."""
    point = Vector(point)
    if light.kind == "SUN":
        direction, distance = -light.direction, 1e9
    else:
        ray = light.position - point
        direction, distance = ray.normalized(), ray.length - 1e-3
    if surface.smooth:
        if direction.dot(Vector(normal)) <= 0:
            return False  # facing away: already dark from its own shading
        start = on_curve(surface, point) + Vector(normal) * 1e-4
    else:
        # A flat surface gathers faces up to a millimetre out of true: start clear of them.
        start = point + Vector(normal) * 2e-3
    return tree.ray_cast(start, direction, distance)[0] is not None


def face_tree(faces):
    """A ray-casting tree whose hit index is the position in `faces`."""
    coords, indices = [], []
    for face in faces:
        indices.append(list(range(len(coords), len(coords) + len(face.points))))
        coords.extend(face.points)
    return BVHTree.FromPolygons(coords, indices)


def intersection_edges(camera, entries, polygons):
    """Edges where faces pass through each other, so visibility splits there."""
    if not entries:
        return []
    low = np.array([np.min(np.array(f.points), axis=0) for f, _ in entries])
    high = np.array([np.max(np.array(f.points), axis=0) for f, _ in entries])
    segments = []
    for i, (face, surface) in enumerate(entries):
        near = np.all((low[i + 1:] <= high[i] + 1e-5) & (high[i + 1:] >= low[i] - 1e-5), axis=1)
        for j in np.nonzero(near)[0] + i + 1:
            other, other_surface = entries[j]
            if surface is other_surface:
                continue
            for a, b in geometry.crossing_segment(face.points, face.normal, other.points, other.normal) or []:
                projected = camera.segment(a, b)
                if projected is not None:
                    segments.append(projected)
    return segments


def silhouette_edges(faces, light):
    """Edges that can form the outline of a shadow cast by this light."""
    edges = {}
    for face in faces:
        if not face.casts:
            continue
        toward = -light.direction if light.kind == "SUN" else light.position - face.points[0]
        lit_side = face.normal.dot(toward) > 0
        for i, key in enumerate(face.edge_keys):
            entry = edges.setdefault((face.owner, key), [face.points[i], face.points[(i + 1) % len(face.points)], []])
            entry[2].append(lit_side)
    return [(a, b) for a, b, sides in edges.values() if len(sides) != 2 or sides[0] != sides[1]]


def plane_key(surface):
    return (tuple(round(c, 3) for c in surface.normal), round(surface.offset, 3))


def receiving_planes(camera, surfaces, verts):
    """Each visible plane once, with the screen box of everything visible on it."""
    planes, facets = {}, []
    for surface in surfaces:
        if not surface.cells:
            continue
        if surface.smooth:
            # Shadows are cut facet by facet on curved surfaces.
            for face in surface.faces:
                if id(face) not in surface.seen:
                    continue  # hidden, so no shadow on it can be seen
                polygon = camera.polygon(face.points)
                if polygon is None:
                    continue
                normal = face.normal
                facet = Surface(surface.object_name, surface.owner, surface.material, normal,
                                normal.dot(face.points[0]), smooth=True)
                facets.append((facet, polygon.min(axis=0), polygon.max(axis=0)))
            continue
        used = verts[np.unique(np.array(surface.cells))]
        low, high = used.min(axis=0), used.max(axis=0)
        key = plane_key(surface)
        if key in planes:
            _, other_low, other_high = planes[key]
            low, high = np.minimum(low, other_low), np.maximum(high, other_high)
        planes[key] = (surface, low, high)
    return list(planes.values()) + facets


def shadow_segments(camera, planes, edges, light):
    """Project caster outlines from the light onto every visible plane."""
    segments = []
    if not edges:
        return segments
    starts = np.array([e[0] for e in edges])
    ends = np.array([e[1] for e in edges])
    for surface, low, high in planes:
        normal = np.array(surface.normal)
        h0 = starts @ normal - surface.offset
        h1 = ends @ normal - surface.offset
        if light.kind == "SUN":
            toward = -np.array(light.direction)
            rise = float(toward @ normal)
            if rise <= 1e-6:
                continue
            top = np.inf
        else:
            top = float(np.array(light.position) @ normal - surface.offset)
            if top <= 1e-4:
                continue
        floor, ceiling = 1e-4, top - 1e-3
        usable = (np.maximum(h0, h1) > floor) & (np.minimum(h0, h1) < ceiling)
        if not usable.any():
            continue
        a, b, ha, hb = starts[usable], ends[usable], h0[usable], h1[usable]
        # Keep the part of each edge that lies between the plane and the light.
        change = np.where(np.abs(hb - ha) > 1e-12, hb - ha, 1e-12)
        ta, tb = (floor - ha) / change, (ceiling - ha) / change
        t0 = np.clip(np.minimum(ta, tb), 0, 1)
        t1 = np.clip(np.maximum(ta, tb), 0, 1)
        keep = t0 < t1
        projected = []
        for t in (t0[keep], t1[keep]):
            p = a[keep] + (b[keep] - a[keep]) * t[:, None]
            h = ha[keep] + (hb[keep] - ha[keep]) * t
            if light.kind == "SUN":
                projected.append(p - toward * (h / rise)[:, None])
            else:
                position = np.array(light.position)
                projected.append(position + (p - position) * (top / (top - h))[:, None])
        segments.extend(camera.segments(projected[0], projected[1], low, high))
    return segments


def cone_points(light, normal, offset, steps=180, angle=None):
    """Where the edge of a spotlight's cone meets a plane, in order. Misses are None."""
    axes = light.matrix.to_3x3().normalized()
    x, y = axes @ Vector((1, 0, 0)), axes @ Vector((0, 1, 0))
    angle = light.half_angle if angle is None else angle
    sin, cos = math.sin(angle), math.cos(angle)
    height = normal.dot(light.position) - offset
    points = []
    for a in np.linspace(0, 2 * math.pi, steps + 1):
        ray = light.direction * cos + (x * math.cos(a) + y * math.sin(a)) * sin
        fall = -normal.dot(ray)
        points.append(light.position + ray * (height / fall) if height > 1e-4 and fall > 1e-3 else None)
    return points


def cone_segments(camera, planes, light, angle=None):
    """The outline of a spotlight's cone on every visible plane."""
    segments = []
    if light.kind != "SPOT" or light.half_angle >= math.pi / 2 - 1e-3:
        return segments
    for surface, low, high in planes:
        if surface.smooth:
            continue  # the gradient fades curved surfaces, so no cut is needed
        points = cone_points(light, surface.normal, surface.offset, angle=angle)
        pairs = [(a, b) for a, b in zip(points, points[1:]) if a is not None and b is not None]
        if pairs:
            starts, ends = np.array(pairs).transpose(1, 0, 2)
            segments.extend(camera.segments(starts, ends, low, high))
    return segments


def towards(light, points):
    """Unit vectors from points (..., 3) to a light."""
    if light.kind == "SUN":
        return np.zeros_like(points) - np.array(light.direction)
    ray = np.array(light.position) - points
    return ray / np.maximum(np.linalg.norm(ray, axis=-1, keepdims=True), 1e-9)


def solid_cone_cos(light):
    """Where a solid spotlight shape ends: halfway across its soft edge."""
    return min(1.0, light.cos_half + 0.5 / light.spot_smooth)


def solid_lit(surface, light, points, normals):
    """Where a light falls when it is drawn as a solid shape with a hard edge."""
    lit = falloff(light, normals, points) > 0
    if light.kind == "SPOT":
        lit &= cone(light, points) >= 0.5
    if surface.smooth:
        lit &= np.sum(towards(light, points) * normals, axis=1) > TERMINATOR
    return lit


def finer(points, normals, parts=4):
    """Split facets whose shading turns sharply, so a line across them can bend."""
    sharp = np.min([np.sum(normals[:, i] * normals[:, i - 1], axis=1) for i in range(3)], axis=0) < 0.95
    if not sharp.any():
        return points, normals
    corners = []  # weights of the three old corners at each new one
    for i in range(parts):
        for j in range(parts - i):
            a, b, c, d = (i, j), (i + 1, j), (i, j + 1), (i + 1, j + 1)
            corners.append((a, b, c))
            if i + j < parts - 1:
                corners.append((b, d, c))
    weights = np.array([[(parts - i - j, i, j) for i, j in tri] for tri in corners], float) / parts
    split = lambda values: np.einsum("tcw,fwx->ftcx", weights, values[sharp]).reshape(-1, 3, 3)
    turned = split(normals)
    turned /= np.maximum(np.linalg.norm(turned, axis=2, keepdims=True), 1e-9)
    return (np.concatenate((points[~sharp], split(points))),
            np.concatenate((normals[~sharp], turned)))


def edge_segments(camera, surfaces, light):
    """For solid fills, the lines on curved surfaces where a light stops.

    They are where the shading turns away from the lamp and where a spotlight's
    cone ends. Gradients fade across both, so only solid fills need them.
    """
    segments = []
    for surface in surfaces:
        if not surface.smooth:
            continue
        shown = [i for i, face in enumerate(surface.faces) if id(face) in surface.seen]
        if not shown:
            continue
        points = np.array([surface.faces[i].points for i in shown], float)  # (faces, 3, 3)
        normals = np.array([surface.normals[i] for i in shown], float)
        points, normals = finer(points, normals)
        unit = towards(light, points)
        fields = [np.sum(unit * normals, axis=2) - TERMINATOR]
        if light.kind == "SPOT":
            fields.append(-(unit @ np.array(light.direction)) - solid_cone_cos(light))
        for field in fields:
            above = field > 0
            mixed = above.any(axis=1) & ~above.all(axis=1)
            if not mixed.any():
                continue
            corners, value, above = points[mixed], field[mixed], above[mixed]
            # The line runs from one edge to another around the odd corner out.
            lone = np.where(above.sum(axis=1) == 1, above.argmax(axis=1), (~above).argmax(axis=1))
            rows = np.arange(len(lone))
            ends = []
            for step in (1, 2):
                other = (lone + step) % 3
                t = value[rows, lone] / (value[rows, lone] - value[rows, other])
                ends.append(corners[rows, lone] + (corners[rows, other] - corners[rows, lone]) * t[:, None])
            segments.extend(camera.segments(*ends))
    return segments


def soft_spot(light):
    return light.kind == "SPOT" and light.spot_smooth < 1e3


def outline_ellipse(camera, light, surface, angle):
    """The screen ellipse a cone angle draws on a surface, or one matching the part in view.

    A spotlight tilted near the horizon only partly closes on a floor; the arc
    near the frame is still matched well by a large ellipse.
    """
    points = cone_points(light, surface.normal, surface.offset, 180, angle)
    hit = [p for p in points if p is not None]
    if len(hit) < 12:
        return None
    clip = camera.clip_space(hit)
    screen = camera.screen(clip[clip[:, 3] > 1e-4])
    if len(hit) < len(points) or len(screen) < len(hit):
        size = np.array((camera.width, camera.height), float)
        screen = screen[np.all((screen > -0.5 * size) & (screen < 1.5 * size), axis=1)]
    if len(screen) < 12:
        return None
    ellipse = fit_ellipse(screen)
    if ellipse is None:
        return None
    cx, cy, a, b, tilt = ellipse
    x, y = screen[:, 0] - cx, screen[:, 1] - cy
    u = (x * math.cos(tilt) + y * math.sin(tilt)) / a
    v = (-x * math.sin(tilt) + y * math.cos(tilt)) / b
    # A poor match would put the edge in the wrong place.
    return ellipse if np.abs(np.hypot(u, v) - 1).max() < 0.03 else None


def cone_ellipse(camera, light, surface):
    """(cx, cy, a, b, angle, focus) where a soft spotlight fades out on a surface, if known.

    The focus is chosen so the gradient's rings follow both the outer and the
    inner edge of the soft rim.
    """
    if not soft_spot(light) or light.half_angle >= math.pi / 2 - 1e-3:
        return None
    outer = outline_ellipse(camera, light, surface, light.half_angle)
    if outer is None:
        return None
    inner = outline_ellipse(camera, light, surface,
                            math.acos(min(1.0, light.cos_half + 1.0 / light.spot_smooth)))
    cx, cy, a, b, tilt = outer
    focus = None
    if inner is not None:
        dx, dy = inner[0] - cx, inner[1] - cy
        cos, sin = math.cos(tilt), math.sin(tilt)
        middle = np.array(((dx * cos + dy * sin) / a, (-dx * sin + dy * cos) / b))
        ratio = math.sqrt(inner[2] * inner[3] / (a * b))
        if ratio < 0.999:
            u, v = middle / (1 - ratio)
            length = math.hypot(u, v)
            if length > 0.9:
                u, v = u / length * 0.9, v / length * 0.9
            focus = (cx + u * a * cos - v * b * sin, cy + u * a * sin + v * b * cos)
    return outer + (focus,)


def fit_ellipse(points):
    """(cx, cy, a, b, angle) of the ellipse through the points, or None."""
    mean, scale = points.mean(axis=0), points.std() or 1.0
    x, y = ((points - mean) / scale).T
    design = np.column_stack((x * x, x * y, y * y, x, y, np.ones_like(x)))
    a, b, c, d, e, f = np.linalg.svd(design, full_matrices=False)[2][-1]
    matrix = np.array(((a, b / 2), (b / 2, c)))
    if np.linalg.det(matrix) <= 1e-12:
        return None
    centre = np.linalg.solve(matrix, (-d / 2, -e / 2))
    level = centre @ matrix @ centre - f
    eigen, vectors = np.linalg.eigh(matrix / level)
    if eigen.min() <= 0:
        return None
    radii = scale / np.sqrt(eigen)
    cx, cy = centre * scale + mean
    return cx, cy, radii[0], radii[1], math.atan2(vectors[1, 0], vectors[0, 0])


def falloff(light, normal, points):
    """Brightness from distance and tilt at each point, ignoring colour, cone and shadows."""
    n = np.array(normal)  # one for all points, or one each
    if light.kind == "SUN":
        cos = np.clip(n @ -np.array(light.direction), 0, None)
        return np.zeros(len(points)) + light.power * cos / math.pi
    to_light = np.array(light.position) - points
    distance = np.maximum(np.linalg.norm(to_light, axis=1), 1e-4)
    cos = np.clip(np.sum(to_light / distance[:, None] * n, axis=1), 0, None)
    return light.power / (4 * math.pi) * cos / distance ** 2 / math.pi


def cone(light, points):
    """How much of a spotlight's cone each point gets, 0..1."""
    if light.kind != "SPOT":
        return np.ones(len(points))
    to_light = np.array(light.position) - points
    unit = to_light / np.maximum(np.linalg.norm(to_light, axis=1), 1e-4)[:, None]
    angle_cos = -(unit @ np.array(light.direction))
    s = np.clip((angle_cos - light.cos_half) * light.spot_smooth, 0, 1)
    return s * s * (3 - 2 * s)


def brightness(light, normal, points):
    return falloff(light, normal, points) * cone(light, points)


def sky_openness(surface, verts, camera, tree, rays=96):
    """Share of the world's light that reaches a surface, averaged over what is visible."""
    points, weights, _ = sample_region(verts, surface.cells)
    # Pick by area, or crowds of tiny cells would dominate the average.
    points = points[np.random.default_rng(2).choice(len(points), 48, p=weights / weights.sum())]
    world, normals = locate(camera, surface, points)
    # A fixed, cosine-weighted spread of directions over the hemisphere.
    index = np.arange(rays) + 0.5
    radius, angle = np.sqrt(index / rays), index * math.pi * (3 - math.sqrt(5))
    height = np.sqrt(1 - index / rays)
    spread = [Vector((r * math.cos(a), r * math.sin(a), z)) for r, a, z in zip(radius, angle, height)]
    open_rays = 0
    for point, normal in zip(world, normals):
        normal = Vector(normal)
        spin = normal.to_track_quat("Z", "Y")
        directions = [spin @ d for d in spread]
        start = Vector(point) + normal * max(1e-3, surface.reach)
        open_rays += sum(tree.ray_cast(start, d)[0] is None for d in directions)
    return open_rays / (len(world) * rays)


def sunward(camera, surface, light, verts, points, normals):
    """Where to test each cell of a curve for shadow: somewhere its light can fall.

    A cell whose centre faces away may still catch the lamp towards one corner,
    and unless that corner is tested it shows as a fleck of light inside a shadow.
    """
    away = np.nonzero(np.sum(towards(light, points) * normals, axis=1) <= 0)[0]
    if not len(away):
        return points, normals
    corners = verts[np.array([surface.cells[i] for i in away])]
    inner = (0.7 * corners + 0.1 * corners.sum(axis=1, keepdims=True)).reshape(-1, 2)  # just inside each corner
    found, facing = locate(camera, surface, inner)
    best = np.sum(towards(light, found) * facing, axis=1).reshape(-1, 3).argmax(axis=1) + 3 * np.arange(len(away))
    points, normals = points.copy(), normals.copy()
    points[away], normals[away] = found[best], facing[best]
    return points, normals


def lit_cells(surface, light, tree, points, normals, ignore_cone=False, solid=False, tested=None):
    """Which of a surface's visible cells this light reaches.

    A curved surface keeps its dark side, which the gradient shades; only cast
    shadows are cut out of it. With solid fills the dark side is cut off too.
    """
    if solid:
        lit = solid_lit(surface, light, points, normals)
    else:
        lit = (falloff if ignore_cone else brightness)(light, normals, points) > 0
    shaded = surface.smooth and not solid
    if surface.smooth and not lit.any():
        return []
    result = []
    for cell, point, normal, reached in zip(surface.cells, *(tested or (points, normals)), lit):
        if not (reached or shaded):
            continue
        if light.shadows and tree is not None and blocked(surface, light, tree, point, normal):
            continue
        result.append(cell)
    return result


@functools.lru_cache(maxsize=None)
def barycentric(side):
    """Centres of the side * side small triangles that tile one triangle."""
    cells = []
    for i in range(side):
        for j in range(side - i):
            cells.append(((i + 1 / 3) / side, (j + 1 / 3) / side))
            if j < side - i - 1:
                cells.append(((i + 2 / 3) / side, (j + 2 / 3) / side))
    return np.array(cells)


def sample_region(verts, triangles):
    """Points spread over the triangles, the area and triangle each one stands for."""
    corners = verts[np.array(triangles)]
    ab, ac = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    areas = 0.5 * np.abs(ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0])
    total = areas.sum()
    per_sample = max(total / MAX_SAMPLES, 12.0)
    usable = areas > min(1e-6, total * 1e-6)
    sides = np.clip(np.ceil(np.sqrt(areas / per_sample)), 1, 30).astype(int)
    points, weights, owners = [], [], []
    for side in np.unique(sides[usable]):
        numbers = np.nonzero(usable & (sides == side))[0]
        bary = barycentric(int(side))
        spread = (corners[numbers, None, 0] + bary[None, :, :1] * ab[numbers, None]
                  + bary[None, :, 1:] * ac[numbers, None])
        points.append(spread.reshape(-1, 2))
        weights.append(np.repeat(areas[numbers] / len(bary), len(bary)))
        owners.append(np.repeat(numbers, len(bary)))
    points, weights, owners = np.vstack(points), np.concatenate(weights), np.concatenate(owners)
    order = np.argsort(owners, kind="stable")  # triangle by triangle
    points, weights, owners = points[order], weights[order], owners[order]
    if len(points) > MAX_SAMPLES * 3:
        keep = np.random.default_rng(1).choice(len(points), MAX_SAMPLES * 3, replace=False, p=weights / weights.sum())
        points, weights, owners = points[keep], np.full(len(keep), total / len(keep)), owners[keep]
    return points, weights, owners


def rim_samples(camera, light, surface, loops):
    """Extra sample points across a spotlight's soft edge, where it falls in `loops`.

    A bright lamp stays white until very near the edge, so evenly spread
    samples barely notice where it fades.
    """
    inner = math.acos(min(1.0, light.cos_half + 1.0 / light.spot_smooth))
    points = [p for angle in np.linspace(inner, light.half_angle, 12)
              for p in cone_points(light, surface.normal, surface.offset, 90, angle) if p is not None]
    if not points:
        return np.zeros((0, 2))
    clip = camera.clip_space(points)
    screen = camera.screen(clip[clip[:, 3] > 1e-4])
    return screen[geometry.inside(screen, loops)]


def fit_guesses(samples, values, weights):
    """Starting ellipses for the fit: around the bright part, and around everything."""
    peak = samples[int(np.argmax(values))]
    guesses = []
    for threshold in (0.5, 0.0):
        mask = values >= values.max() * threshold
        pts, w = samples[mask], weights[mask] * np.maximum(values[mask], 1e-3)
        centre = (pts * w[:, None]).sum(axis=0) / w.sum()
        d = pts - centre
        covariance = (d * w[:, None]).T @ d / w.sum()
        eigen, vectors = np.linalg.eigh(covariance)
        axis = vectors[:, 1]
        a, b = 2.0 * math.sqrt(max(eigen[1], 1.0)), 2.0 * math.sqrt(max(eigen[0], 1.0))
        guesses.append((centre[0], centre[1], a, b, math.atan2(axis[1], axis[0]), peak))
    return guesses


def hex_color(rgb):
    return "#%02x%02x%02x" % tuple(int(round(float(c) * 255)) for c in np.clip(rgb, 0, 1))


def svg_id(*parts):
    return "-".join(re.sub(r"[^A-Za-z0-9]+", "_", str(p)).strip("_") or "x" for p in parts)


def path_data(loops):
    out = []
    for loop in loops:
        out.append("M" + " L".join("%.2f %.2f" % (x, y) for x, y in loop) + " Z")
    return "".join(out)


def region_area(verts, triangles):
    if not triangles:
        return 0.0
    corners = verts[np.array(triangles)]
    ab, ac = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    return float(0.5 * np.abs(ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]).sum())


def region_loops(verts, triangles):
    if region_area(verts, triangles) < MIN_REGION_AREA:
        return []
    return geometry.outline(verts, triangles)


def reference_image(scene):
    """Render the frame and return it as a base64 PNG."""
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "reference.png")
    settings = scene.render.image_settings
    saved = (scene.render.filepath, settings.file_format)
    try:
        settings.file_format = "PNG"
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        with open(path, "rb") as handle:
            return base64.b64encode(handle.read()).decode("ascii")
    finally:
        scene.render.filepath, settings.file_format = saved
        if os.path.exists(path):
            os.remove(path)
        os.rmdir(folder)


@dataclass
class Layer:
    """One light on one surface."""
    light: object
    surface: object
    cells: list
    samples: np.ndarray
    weights: np.ndarray
    mask: np.ndarray  # spotlight cone per sample, or None
    rim: tuple  # ellipse where the cone fades out, or None
    grid: object = None  # a curved surface's light, pixel by pixel


@dataclass
class Grid:
    """Pixels spread over a curved surface, to draw contours of its light."""
    origin: np.ndarray  # screen position of the grid's corner
    step: float  # screen pixels per grid pixel
    shape: tuple  # (rows, columns)
    rows: np.ndarray
    cols: np.ndarray
    cells: np.ndarray  # which of the surface's cells each pixel is in
    points: np.ndarray
    normals: np.ndarray


def surface_grid(camera, surface, verts):
    corners = verts[np.array(surface.cells)]
    low, high = corners.min(axis=(0, 1)), corners.max(axis=(0, 1))
    step = max(1.5, math.sqrt(region_area(verts, surface.cells) / FORM_PIXELS))
    low, high = low - 4 * step, high + 4 * step  # room for contours to run past the outline
    width, height = (np.ceil((high - low) / step).astype(int) + 1).tolist()
    cells = geometry.raster((corners - low) / step, width, height)
    rows, cols = np.nonzero(cells >= 0)
    if not len(rows):
        return None
    points, normals = locate(camera, surface, low + (np.column_stack((cols, rows)) + 0.5) * step)
    return Grid(low, step, (height, width), rows, cols, cells[rows, cols], points, normals)


def only(grid, numbers):
    """The part of a grid lying in the numbered cells."""
    keep = np.isin(grid.cells, numbers)
    return replace(grid, rows=grid.rows[keep], cols=grid.cols[keep], cells=grid.cells[keep],
                   points=grid.points[keep], normals=grid.normals[keep])


def plan_layers(camera, surfaces, lights, tree, verts, base_linear, solid=False):
    """Work out where each light falls and which linear colours to convert.

    For every layer the batch holds three arrays of colours per sample: what is
    already underneath, with this light added, and with its cone applied.
    """
    layers, batch = [], []
    for surface in surfaces:
        albedo = surface.material.albedo
        if not albedo.any():
            continue
        centres = verts[np.array(surface.cells)].mean(axis=1)
        points, normals = locate(camera, surface, centres)
        earlier = []  # (light, set of lit cell numbers)
        number_of = {cell: i for i, cell in enumerate(surface.cells)}
        whole = surface_grid(camera, surface, verts) if surface.smooth and not solid else None
        for light in lights:
            tested = None
            if whole is not None and light.shadows and tree is not None:
                tested = sunward(camera, surface, light, verts, points, normals)
            cells = lit_cells(surface, light, tree, points, normals, solid=solid, tested=tested)
            if not cells or not region_loops(verts, cells):
                continue
            rim = None if surface.smooth or solid else cone_ellipse(camera, light, surface)
            if rim is not None:
                # The cone gradient fades the light out, so the shape only needs the shadows.
                reached = set(lit_cells(surface, light, tree, points, normals, ignore_cone=True))
                inside = cone(light, points) > 0
                cells = [c for i, c in enumerate(surface.cells) if c in reached or not inside[i]]
            samples, weights, owners = sample_region(verts, cells)
            cell_numbers = np.array([number_of[c] for c in cells])[owners]
            if soft_spot(light) and not surface.smooth and not solid and region_area(verts, cells) >= SMALL_AREA:
                extra = rim_samples(camera, light, surface, region_loops(verts, cells))
                if len(extra):
                    # Each takes the shadows of the nearest ordinary sample.
                    nearest = np.array([int(np.argmin(((samples - p) ** 2).sum(axis=1))) for p in extra])
                    share = 0.25 * weights.sum() / len(extra)
                    samples = np.vstack((samples, extra))
                    weights = np.concatenate((weights, np.full(len(extra), share)))
                    cell_numbers = np.concatenate((cell_numbers, cell_numbers[nearest]))
            world, shading = locate(camera, surface, samples)

            below = np.zeros((len(samples), 3))
            for other, lit in earlier:
                seen = np.isin(cell_numbers, lit)
                below += np.outer(brightness(other, shading, world) * seen, other.color)
            plain = falloff(light, shading, world)
            shape = cone(light, world)
            mask = shape if soft_spot(light) and not solid else None
            # On a curve the cone needs its own layer only if its edge crosses the surface.
            if surface.smooth and mask is not None and not (mask.min() < 0.05 and mask.max() > 0.95):
                mask = None
            if mask is None:
                plain = plain * shape
            under = base_linear(surface) + albedo * below
            full = under + np.outer(plain, albedo * light.color)
            coned = under + np.outer(plain * (1 if mask is None else mask), albedo * light.color)
            batch.extend((under, full, coned))
            grid = None
            if whole is not None:
                grid = only(whole, [number_of[c] for c in cells])
                below = np.zeros((len(grid.rows), 3))
                for other, lit in earlier:
                    seen = np.isin(grid.cells, lit)
                    below += np.outer(brightness(other, grid.normals, grid.points) * seen, other.color)
                floor = base_linear(surface) + albedo * below
                value = brightness(light, grid.normals, grid.points)
                batch.extend((floor, floor + np.outer(value, albedo * light.color)))
            layers.append(Layer(light, surface, cells, samples, weights, mask, rim, grid))
            earlier.append((light, [number_of[c] for c in cells]))
    return layers, batch


def fit_shape(surface, samples, values, weights, guesses, rim=None, quick=False, under=1.0, smooth=1.0):
    """A radial gradient, or on curved surfaces a linear one if that is as good."""
    radial = gradient.fit(samples, values, weights, guesses, rim, quick=quick, under=under, smooth=smooth)
    if not surface.smooth:
        return radial
    linear, error = gradient.fit_linear(samples, values, weights, under, smooth)
    # Linear is simpler to adjust by hand, so radial has to be clearly better.
    return radial if gradient.error_of(radial, samples, values, weights, under, smooth) < 0.8 * error else linear


def screen_layer(under, over):
    """The colour that, screen blended onto `under`, gives `over`."""
    return np.clip((over - under) / np.maximum(1 - under, 1 / 255), 0, 1)


def draw_solid(number, layer, under, full, verts):
    """One flat colour for a light on a surface: the average of what it adds."""
    weights = layer.weights[:, None]
    # Screen blending adds less over bright paint; allowing for that makes the
    # blended shape average out to the same as the render.
    added = (weights * np.clip(full - under, 0, None)).sum(axis=0)
    room = (weights * np.maximum(1 - under, 1 / 255)).sum(axis=0)
    colour = np.clip(added / room, 0, 1)
    if colour @ LUMINANCE < 1 / 512:
        return None
    fill = hex_color(colour)
    return '<path id="BL-Lit-%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
        svg_id(layer.light.name, layer.surface.object_name, number), fill,
        path_data(region_loops(verts, layer.cells)), seam_stroke(layer.surface, fill))


def draw_layer(number, layer, under, full, coned, camera, verts, defs):
    samples, weights = layer.samples, layer.weights
    colors = screen_layer(under, full)
    level = colors @ LUMINANCE
    if level.max() < 1 / 512:
        return None
    area = region_area(verts, layer.cells)
    quick = area < SMALL_AREA
    mask, rim = layer.mask, None
    if mask is not None and quick:
        # A small facet gets one gradient with the cone built in: simpler to edit.
        colors = screen_layer(under, coned)
        level = colors @ LUMINANCE
        if level.max() < 1 / 512:
            return None
        mask, rim = None, layer.rim
    target = level / level.max()
    # Falloff that the cone hides matters much less to the fit.
    fit_weights = weights if mask is None else weights * (0.03 + mask)
    # Where the light hardly changes, a flat colour looks the same and edits more easily.
    if np.ptp(colors, axis=0).max() <= (FLAT_SMALL if quick else FLAT_LARGE):
        fill = hex_color(np.average(colors, axis=0, weights=fit_weights))
    else:
        guesses = fit_guesses(samples, target, fit_weights)
        # Shading on a curve is uneven: keep the stops gentle, or it shows as stripes.
        smooth = SMOOTH_STOPS if layer.surface.smooth else 1.0
        fitted = fit_shape(layer.surface, samples, target, fit_weights, guesses, rim, quick=quick, smooth=smooth)
        name = svg_id("BL", "Grad", number)
        defs.append(gradient_def(name, fitted,
                                 gradient.stops_for(fitted, samples, colors, fit_weights, smooth=smooth)))
        fill = "url(#%s)" % name
    shape = path_data(region_loops(verts, layer.cells))
    label = svg_id(layer.light.name, layer.surface.object_name, number)
    if mask is None or mask.min() > 0.999:
        return '<path id="BL-Lit-%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
            label, fill, shape, seam_stroke(layer.surface, fill))

    # A second gradient multiplied on top draws the cone's soft edge. Both are
    # clipped by one shape, which avoids fringes along shared edges.
    # It is coloured: a bright lamp fades through its own hue, not through grey.
    lit = screen_layer(under, coned)
    ratio = np.clip((lit @ LUMINANCE) / np.maximum(level, 1e-6), 0, 1)
    ratios = np.where(colors > 1 / 255, np.clip(lit / np.maximum(colors, 1 / 255), 0, 1), ratio[:, None])
    mask_weights = weights * (0.02 + target)
    fitted = gradient.fit(samples, ratio, mask_weights, fit_guesses(samples, ratio, mask_weights), layer.rim,
                          quick=quick)
    channel_weights = weights[:, None] * (0.02 + colors)
    tones = gradient.tinted_stops(fitted, samples, ratios, channel_weights, np.ones(3), 1e-4)
    mask_name = svg_id("BL", "Cone", number)
    defs.append(gradient_def(mask_name, fitted, tones))
    clip_name = svg_id("BL", "Clip", number)
    # Grown slightly, so neighbouring surfaces leave no hairline between them.
    grown = path_data([geometry.grow(loop, 0.5) for loop in region_loops(verts, layer.cells)])
    defs.append('<clipPath id="%s"><path clip-rule="evenodd" d="%s"/></clipPath>' % (clip_name, grown))
    used = verts[np.unique(np.array(layer.cells))]
    low, high = used.min(axis=0) - 2, used.max(axis=0) + 2
    box = 'x="%.2f" y="%.2f" width="%.2f" height="%.2f"' % (low[0], low[1], high[0] - low[0], high[1] - low[1])
    return ('<g id="BL-Spot-%s" clip-path="url(#%s)">'
            '<rect id="BL-Lit-%s" %s fill="%s"/>'
            '<rect id="BL-Mask-%s" %s fill="url(#%s)" style="mix-blend-mode:multiply"/></g>' % (
                label, clip_name, label, box, fill, label, box, mask_name))


def draw_form(number, layer, under, over, floor, shaded, camera, verts, defs):
    """Light on a smooth surface.

    One gradient where that is true to the form, so it stays easy to edit;
    otherwise contour bands, which wrap around whatever the shape does.
    """
    grid = layer.grid
    if not len(grid.rows):
        return None
    colors = screen_layer(floor, shaded)
    level = colors @ LUMINANCE
    if level.max() < 1 / 512:
        return None
    loops = region_loops(verts, layer.cells)
    shape = path_data(loops)
    label = svg_id(layer.light.name, layer.surface.object_name, number)
    positions = grid.origin + (np.column_stack((grid.cols, grid.rows)) + 0.5) * grid.step

    fill, drawn = None, None
    if np.ptp(colors, axis=0).max() <= FLAT_LARGE:
        fill = hex_color(colors.mean(axis=0))
    else:
        # Try one gradient, fitted to the sparser samples and judged on the grid.
        samples, weights = layer.samples, layer.weights
        sparse = screen_layer(under, over)
        brightest = sparse @ LUMINANCE
        if brightest.max() >= 1 / 512:
            seen = np.maximum(1 - under, 0) ** 2 + 0.002
            weights = weights * seen.mean(axis=1)
            target = brightest / brightest.max()
            quick = region_area(verts, layer.cells) < SMALL_AREA
            guesses = bounce.guesses_for(samples, weights, [], fit_guesses(samples, target, weights))
            fitted = fit_shape(layer.surface, samples, target, weights, guesses, quick=quick)
            stops = gradient.stops_for(fitted, samples, sparse, weights)
            offsets = gradient.offsets_at(fitted[0], positions)
            drawn = np.column_stack([np.interp(offsets, gradient.OFFSETS, c) for c in stops.T])
            stray = (np.abs(drawn - colors) * (1 - floor)).max(axis=1)
            if np.percentile(stray, 92) <= FORM_TOLERANCE:
                name = svg_id("BL", "Grad", number)
                defs.append(gradient_def(name, fitted, stops))
                fill = "url(#%s)" % name
    if fill is not None:
        return '<path id="BL-Lit-%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
            label, fill, shape, seam_stroke(layer.surface, fill))

    bands = contour_bands(grid, colors, level)
    clip_name = svg_id("BL", "Clip", number)
    # Grown slightly, so neighbouring surfaces leave no hairline between them.
    grown = path_data([geometry.grow(loop, 0.5) for loop in loops])
    defs.append('<clipPath id="%s"><path clip-rule="evenodd" d="%s"/></clipPath>' % (clip_name, grown))
    elements = ['<g id="BL-Form-%s" clip-path="url(#%s)">' % (label, clip_name),
                '<path id="BL-Lit-%s" fill="%s" fill-rule="evenodd" d="%s"/>' % (label, hex_color(bands[0][1]),
                    # Past the clip, so the edge is smoothed once and not twice.
                    path_data([geometry.grow(loop, 2.0) for loop in loops]))]
    for step, (outlines, colour) in enumerate(bands[1:], 1):
        elements.append('<path id="BL-Band-%s-%d" fill="%s" fill-rule="evenodd" d="%s"/>' % (
            label, step, hex_color(colour), path_data(outlines)))
    return "".join(elements) + "</g>"


def contour_bands(grid, colors, level, weights=None):
    """Nested shapes [(loops, colour)] of rising light; the first is everything.

    `weights` (N, 3), if given, says which pixels of a band its colour is judged by.
    """
    low, high = float(level.min()), float(level.max())
    count = int(min(max(math.ceil((high - low) / BAND_STEP), 3), MOST_BANDS))
    field, known = np.zeros(grid.shape), np.zeros(grid.shape)
    field[grid.rows, grid.cols], known[grid.rows, grid.cols] = level, 1
    # Smooth away the facets, and carry the light a little past the edges.
    spread = cutout.blur(known, 1.2)
    field = np.where(spread > 1e-3, cutout.blur(field, 1.2) / np.maximum(spread, 1e-3), low - 1)
    smoothed = field[grid.rows, grid.cols]
    edges = low + (high - low) * np.arange(count + 1) / count
    which = np.clip(np.searchsorted(edges, smoothed, side="right") - 1, 0, count - 1)

    def colour(own):
        if weights is None:
            return colors[own].mean(axis=0)
        return (weights[own] * colors[own]).sum(axis=0) / weights[own].sum(axis=0)

    bands = [(None, colour(which == 0) if (which == 0).any() else colors[np.argmin(level)])]
    for step in range(1, count):
        own = which == step
        if not own.any():
            continue
        loops = []
        for loop in cutout.contours(np.pad(field, 1, constant_values=low - 1), edges[step]):
            if abs(geometry.signed_area(loop)) < 6:
                continue
            simple = cutout.reduce_loop(loop, 0.5)
            if len(simple) >= 3:
                loops.append(grid.origin + (simple - 0.5) * grid.step)
        if loops:
            bands.append((loops, colour(own)))
    return bands


def seam_stroke(surface, fill):
    """A hairline in the fill colour, so neighbouring facets leave no gap between them."""
    if not surface.faceted:
        return ""
    return ' stroke="%s" stroke-width="0.8" stroke-linejoin="round"' % fill


def gradient_def(name, fitted, colors):
    stops = "".join('<stop offset="%.4f" stop-color="%s"/>' % (o, hex_color(c))
                    for o, c in zip(gradient.OFFSETS, colors))
    if isinstance(fitted[0][0], str):
        return ('<linearGradient id="%s" gradientUnits="userSpaceOnUse" x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f">'
                '%s</linearGradient>' % ((name,) + tuple(fitted[0][1:]) + (stops,)))
    cx, cy, a, b, angle, fx, fy = gradient.describe(fitted)
    return ('<radialGradient id="%s" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1" fx="%.5f" fy="%.5f" '
            'gradientTransform="translate(%.3f %.3f) rotate(%.4f) scale(%.3f %.3f)">%s</radialGradient>' % (
                name, fx, fy, cx, cy, math.degrees(angle), a, b, stops))


def direct_linear(surface, lights, tree, points, normals, base):
    """Linear colour of a surface at 3D points from direct light alone."""
    total = np.zeros((len(points), 3))
    for light in lights:
        value = brightness(light, normals, points)
        if light.shadows and tree is not None:
            for i in np.nonzero(value > 0)[0]:
                if blocked(surface, light, tree, points[i], normals[i]):
                    value[i] = 0
        total += np.outer(value, light.color)
    return base + surface.material.albedo * total


def light_level(camera, surface, lights, tree, verts, most=40):
    """The light falling on a surface where it is well lit, as linear RGB."""
    cells = np.array(surface.cells)
    centres = verts[cells].mean(axis=1)[::max(1, len(cells) // most)]
    points, normals = locate(camera, surface, centres)
    white = replace(surface, material=replace(surface.material, albedo=np.ones(3)))
    total = direct_linear(white, lights, tree, points, normals, np.zeros(3))
    lit = total[total.max(axis=1) > 0]
    if not len(lit):
        return np.ones(3)
    return lit[np.argsort(lit @ gradient.LUMINANCE)[int(0.6 * (len(lit) - 1))]]


def reference_light(camera, surfaces, lights, tree, verts, ambient, openness, count=4000):
    """One brightness that stands for "fully lit" across the frame.

    It is measured on an even grid of screen points, so it comes out the same
    however the frame happens to have been cut into triangles.
    """
    step = math.sqrt(camera.width * camera.height / count)
    width, height = int(camera.width / step), int(camera.height / step)
    labels = np.full((height, width), -1)
    for index, surface in enumerate(surfaces):
        labels[geometry.raster(verts[np.array(surface.cells)] / step, width, height) >= 0] = index
    levels = []
    for index, surface in enumerate(surfaces):
        rows, cols = np.nonzero(labels == index)
        if not len(rows) or not surface.material.albedo.any():
            continue
        points, normals = locate(camera, surface, (np.column_stack((cols, rows)) + 0.5) * step)
        white = replace(surface, material=replace(surface.material, albedo=np.ones(3)))
        light = direct_linear(white, lights, tree, points, normals, ambient * openness[id(surface)])
        levels.append(light.max(axis=1))
    if not levels:
        return 1.0
    found = np.percentile(np.concatenate(levels), REFERENCE_LIGHT)
    return float(found) if found > 0 else 1.0


def bounce_layers(scene, camera, visible, view, entries, lights, tree, verts, base_linear, solid=False,
                  divisor=None, painted=None):
    """(defs, svg lines) that add bounced light on top of the direct layers."""
    image = bounce.render(scene, min(bounce.RENDER_WIDTH, camera.width))
    height, width = image.shape[:2]
    numbers = {id(s): i for i, s in enumerate(visible)}
    owners = [numbers.get(id(surface), -1) for _, surface in entries]
    positions, ids, depth = bounce.surface_map(camera, view, owners, width, height)
    interior = bounce.inner(ids)

    # What the direct layers already show at every pixel, through the view transform.
    linear = np.zeros((height, width, 3))
    for number, surface in enumerate(visible):
        mask = ids == number
        if mask.any():
            points, normals = locate(camera, surface, positions[mask])
            linear[mask] = direct_linear(surface, lights, tree, points, normals, base_linear(surface))
    under = to_display(scene, linear.reshape(-1, 3).astype(np.float32)).reshape(height, width, 3)
    if divisor is not None:  # both as shares of each surface's paint colour
        # The render is measured against the paint really there, which in a
        # nearly black channel is darker than the one light was worked out on.
        image = image.copy()
        for number, surface in enumerate(visible):
            mask = ids == number
            under[mask] = np.clip(under[mask] / divisor[id(surface)], 0, 1)
            image[mask] = np.clip(image[mask] / np.maximum(painted[id(surface)], 1 / 255), 0, 1)
    smooth = bounce.smooth_pixels(under, ids)

    defs, groups = [], {"Bounced": [], "Bounced_detail": []}
    step = camera.width / width
    rounded = set()
    if not solid:
        area, curved = Counter(), Counter()
        for surface in visible:
            size = region_area(verts, surface.cells)
            area[surface.owner] += size
            curved[surface.owner] += size if surface.smooth else 0
        rounded = {owner for owner in area if curved[owner] > 0.5 * area[owner]}
        paints = {}  # the light shows differently on each material, so they part too
        for surface in visible:
            if surface.owner in rounded:
                paints.setdefault((surface.owner, surface.material.name), []).append(surface)
        for _, surfaces in sorted(paints.items()):
            drawn, gradients = bounce_form(camera, surfaces, verts, under, image,
                                           ids, numbers, depth, positions, interior & smooth)
            groups["Bounced"] += drawn
            defs += gradients
    rng = np.random.default_rng(3)
    for number, surface in enumerate(visible):
        loops = region_loops(verts, surface.cells)
        if not loops or not surface.material.albedo.any() or surface.owner in rounded:
            continue
        mine = ids == number
        for choice in (mine & interior & smooth, mine & interior, mine):
            if choice.sum() >= 6:
                break
        rows, cols = np.nonzero(choice)
        if len(rows):
            samples, below, wanted = positions[rows, cols], under[rows, cols], image[rows, cols]
        else:
            # Smaller than a render pixel: use the nearest one.
            centre = verts[np.array(surface.cells)].mean(axis=(0, 1))
            col = min(width - 1, int(centre[0] / step))
            row = min(height - 1, int(centre[1] * height / camera.height))
            samples, below, wanted = centre[None], under[row, col][None], image[row, col][None]
        if len(samples) > bounce.MAX_PIXELS:
            keep = rng.choice(len(samples), bounce.MAX_PIXELS, replace=False)
            samples, below, wanted = samples[keep], below[keep], wanted[keep]

        if solid:
            # One flat colour: the average light this surface is still missing.
            added = np.clip((wanted - below).sum(axis=0), 0, None)
            colour = np.clip(added / np.maximum(1 - below, 1 / 255).sum(axis=0), 0, 1)
            if colour @ LUMINANCE >= 1 / 255:
                fill = hex_color(colour)
                outline = loops if surface.faceted or surface.smooth else [geometry.grow(l, 0.5) for l in loops]
                groups["Bounced"].append('<path id="BL-Bounce-%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
                    svg_id(surface.object_name, number, 0), fill, path_data(outline), seam_stroke(surface, fill)))
            continue

        # Screen blending can only add light, so this is what is missing.
        missing = np.clip((wanted - below) / np.maximum(1 - below, 0.06), 0, 1)
        if len(samples) >= 6:
            missing = np.clip(missing, 0, np.percentile(missing, 99.5, axis=0))
        shape = loops if surface.faceted or surface.smooth else [geometry.grow(loop, 0.5) for loop in loops]
        area = region_area(verts, surface.cells)
        curved_too = surface.smooth and area >= SMALL_AREA
        layer_count = bounce.LAYERS if area > bounce.BIG * camera.width * camera.height or curved_too else 1
        pools = [] if surface.smooth else [
            p for p in (cone_ellipse(camera, light, surface) for light in lights) if p]
        # Screen blending hides changes over bright paint, so they matter less there.
        room = np.maximum(1 - below, 0)
        seen = room @ LUMINANCE
        channel_weights = room ** 2 + 0.002
        # The hue of this surface's bounce, judged where it can actually be seen.
        level = missing @ LUMINANCE
        weight = (channel_weights * level[:, None] ** 2).sum(axis=0)
        tint = np.where(weight > 1e-9,
                        (channel_weights * missing * level[:, None]).sum(axis=0) / np.maximum(weight, 1e-9), 1.0)
        for pass_number in range(layer_count):
            group = "Bounced" if pass_number == 0 else "Bounced_detail"
            level = missing @ LUMINANCE
            if (level * seen).max() < (1 / 255 if pass_number == 0 else bounce.FAINT):
                break
            weights = channel_weights.mean(axis=1)
            # Later gradients only add brightness, in the surface's own hue.
            pull = bounce.PULL if pass_number == 0 else 10.0
            typical = (channel_weights * missing).sum(axis=0) / channel_weights.sum(axis=0)
            # A channel already at white can hold anything: keep it from tinting the layer.
            shown = channel_weights.mean(axis=0)
            typical = (shown * typical + bounce.HIDDEN * (shown @ typical) / shown.sum()) / (shown + bounce.HIDDEN)
            # A gradient is only worth having where its changes can be seen.
            shows = missing * room
            flat = len(samples) < 40 or np.ptp(np.percentile(shows, (3, 97), axis=0), axis=0).max() <= bounce.FLAT
            if flat:
                if pass_number:
                    break
                drawn = np.tile(typical, (len(samples), 1))
                fill = hex_color(typical)
            else:
                top = max(float(np.percentile(level[seen > 0.04] if (seen > 0.04).any() else level, 99.5)), 1e-3)
                target = np.clip(level / top, 0, 1)
                guesses = bounce.guesses_for(samples, weights, pools, fit_guesses(samples, target, weights))
                quick = area < SMALL_AREA
                bias = 4.0 if pass_number < layer_count - 1 else 1.0
                fitted = fit_shape(surface, samples, target, weights, guesses, quick=quick, under=bias,
                                   smooth=bounce.SMOOTH)
                # On a nearly white surface there is little to measure: count it as
                # little, and hold the stops steady, or they swing into stripes.
                # Extra gradients only add where they must, so they rest at nothing.
                steady = ()
                if channel_weights.mean() < bounce.WHITE:
                    rest = 0.0 if pass_number else float(typical @ LUMINANCE)
                    steady = (rest, bounce.SETTLE, len(samples))
                colors = gradient.tinted_stops(fitted, samples, missing, channel_weights, tint, pull,
                                               bias, bounce.SMOOTH, *steady)
                offsets = gradient.offsets_at(fitted[0], samples)
                drawn = np.column_stack([np.interp(offsets, gradient.OFFSETS, c) for c in colors.T])
                name = svg_id("BL", "Bounce", pass_number, number)
                defs.append(gradient_def(name, fitted, colors))
                fill = "url(#%s)" % name
            groups[group].append('<path id="BL-Bounce-%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
                svg_id(surface.object_name, number, pass_number), fill, path_data(shape),
                seam_stroke(surface, fill)))
            # What this gradient did not supply goes to a second one.
            missing = np.clip((missing - drawn) / np.maximum(1 - drawn, 0.06), 0, 1)

    lines = []
    for group, paths in groups.items():
        if paths:
            lines.append('<g id="BL-Light-%s" style="mix-blend-mode:screen">' % group)
            lines.extend(paths)
            lines.append("</g>")
    return defs, lines


def bounce_form(camera, surfaces, verts, under, image, ids, numbers, depth, positions, sound):
    """(svg elements, gradients) for the bounced light on one rounded or rough object.

    Its many surfaces are no guide to where the light changes, so the light is
    read from the render across the whole object, parted only where one thing
    stands in front of another: one flat fill or gradient where that is true to
    it, and otherwise soft bands.
    """
    surfaces = [s for s in surfaces if s.material.albedo.any()]
    if not surfaces:
        return [], []
    mask = np.isin(ids, [numbers[id(s)] for s in surfaces])
    if not mask.any():
        return [], []
    height, width = ids.shape
    step = np.array((camera.width / width, camera.height / height))
    labels = bounce.regions(mask, depth)

    cells = [cell for s in surfaces for cell in s.cells]
    where = np.clip((verts[np.array(cells)].mean(axis=1) / step).astype(int), 0, (width - 1, height - 1))
    found = labels[where[:, 1], where[:, 0]]
    missed = np.nonzero(found < 0)[0]
    if len(missed):  # slivers between pixel centres go with the nearest pixel
        rows, cols = np.nonzero(mask)
        for i in missed:
            j = np.argmin((cols - where[i, 0]) ** 2 + (rows - where[i, 1]) ** 2)
            found[i] = labels[rows[j], cols[j]]

    room = np.clip(1 - under, 0, 1)
    missing = np.clip((image - under) / np.maximum(room, 0.06), 0, 1)
    # Pixels on edges are a mixture, so they say little where others can.
    weights = (room ** 2 + 0.002) * np.where(sound & mask, 1.0, 0.02)[..., None]
    number = numbers[id(surfaces[0])]
    elements, defs = [], []
    for part, label in enumerate(np.unique(found)):
        loops = region_loops(verts, [cells[i] for i in np.nonzero(found == label)[0]])
        if not loops:
            continue
        rows, cols = np.nonzero(labels == label)
        top, left = max(rows.min() - 6, 0), max(cols.min() - 6, 0)
        box = (slice(top, rows.max() + 7), slice(left, cols.max() + 7))
        colors = bounce.soften(missing[box], weights[box], labels[box] == label)[rows - top, cols - left]
        shown, seen = weights[rows, cols], room[rows, cols]
        typical = (shown * colors).sum(axis=0) / shown.sum(axis=0)
        level = colors @ LUMINANCE
        if (colors * seen).max() < 1 / 255:
            continue
        name = svg_id("BL", "Bounce", surfaces[0].object_name, number, part)
        fill = None
        if len(rows) < 40 or np.ptp(np.percentile(colors * seen, (2, 98), axis=0), axis=0).max() <= bounce.CLOSE:
            fill = hex_color(typical)
        else:
            keep = np.random.default_rng(3).choice(len(rows), min(len(rows), bounce.MAX_PIXELS), replace=False)
            samples = positions[rows[keep], cols[keep]]
            trust = shown[keep].mean(axis=1)
            target = np.clip(level[keep] / max(float(level.max()), 1e-3), 0, 1)
            guesses = bounce.guesses_for(samples, trust, [], fit_guesses(samples, target, trust))
            fitted = fit_shape(surfaces[0], samples, target, trust, guesses, smooth=bounce.SMOOTH)
            stops = gradient.stops_for(fitted, samples, colors[keep], trust, smooth=bounce.SMOOTH)
            offsets = gradient.offsets_at(fitted[0], samples)
            drawn = np.column_stack([np.interp(offsets, gradient.OFFSETS, c) for c in stops.T])
            if np.percentile((np.abs(drawn - colors[keep]) * seen[keep]).max(axis=1), 97) <= bounce.CLOSE:
                gradient_name = svg_id("BL", "Grad", "Bounce", number, part)
                defs.append(gradient_def(gradient_name, fitted, stops))
                fill = "url(#%s)" % gradient_name
        if fill is not None:
            elements.append('<path id="%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
                name, fill, path_data(loops), seam_stroke(surfaces[0], fill)))
            continue

        grid = Grid(np.zeros(2), step, (height, width), rows, cols, None, None, None)
        bands = contour_bands(grid, colors, level, shown)
        clip_name = svg_id("BL", "Clip", "Bounce", number, part)
        grown = path_data([geometry.grow(loop, 0.5) for loop in loops])
        defs.append('<clipPath id="%s"><path clip-rule="evenodd" d="%s"/></clipPath>' % (clip_name, grown))
        group = ['<g id="%s" clip-path="url(#%s)">' % (name, clip_name),
                 '<path fill="%s" fill-rule="evenodd" d="%s"/>' % (
                     hex_color(bands[0][1]), path_data([geometry.grow(loop, 2.0) for loop in loops]))]
        group += ['<path fill="%s" fill-rule="evenodd" d="%s"/>' % (hex_color(colour), path_data(outlines))
                  for outlines, colour in bands[1:]]
        elements.append("".join(group) + "</g>")
    return elements, defs


def output_paths(path, lighting, solid=False, paint_under=True):
    """(file, with bounced light) for each SVG the chosen lighting and fill write."""
    stem, extension = os.path.splitext(path)
    if extension.lower() != ".svg":
        stem = path + "camera_view" if path.endswith(("/", os.sep)) else path
        extension = ".svg"
    tail = ("" if paint_under else "_ontop") + ("_solid" if solid else "") + extension
    both = [(stem + tail, False), (stem + "_bounced" + tail, True)]
    return {"DIRECT": both[:1], "BOUNCED": both[1:], "BOTH": both}[lighting]


def write(path, text):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def export(context, path, include_reference=False, lighting="DIRECT", solid=False, colours=0,
           paint_under=True):
    """Write the SVG or SVGs. Returns a list of warnings.

    With `colours`, textures and pictures are also traced in that many colours.
    With `paint_under`, plain paint colours lie at the bottom and all the
    lighting is one group multiplied over them.
    """
    copies = {}  # meshes kept for rendering, to cut shapes out and measure colours
    try:
        return build_svg(context, path, include_reference, lighting, solid, colours, copies, paint_under)
    finally:
        for mesh, _ in copies.values():
            bpy.data.meshes.remove(mesh)


def build_svg(context, path, include_reference, lighting, solid, colours, copies, paint_under=True):
    scene = context.scene
    depsgraph = context.evaluated_depsgraph_get()
    warnings = set()
    camera = build_camera(context, depsgraph)
    faces = collect_faces(depsgraph, warnings, copies)
    lights = collect_lights(depsgraph, warnings)
    ambient = world_radiance(scene, warnings)
    faces = cutout.apply(context, camera, faces, warnings)

    surfaces, polygons, entries = build_surfaces(camera, faces)
    if not surfaces:
        raise ExportError("The camera does not see any objects")
    if len(surfaces) > 600:
        warnings.add("%d flat surfaces: curved or detailed models make heavy files" % len(surfaces))

    base_segments = intersection_edges(camera, entries, polygons)
    frame = np.array([(0, 0), (camera.width, 0), (camera.width, camera.height), (0, camera.height)], float)
    all_polygons = polygons + [frame]

    view = face_tree([face for face, _ in entries])

    def visible_cells(segments):
        """Cut up the frame and hand each cell to the surface its camera ray hits first."""
        verts, triangles = geometry.arrangement(all_polygons, segments)
        for surface in surfaces:
            surface.cells, surface.seen = [], set()
        centres = verts[np.array(triangles)].mean(axis=1)
        ray_origin, ray_direction = camera.rays(centres)
        for triangle, origin, direction in zip(triangles, ray_origin.tolist(), ray_direction.tolist()):
            index = view.ray_cast(origin, direction)[2]
            if index is not None:
                face, surface = entries[index]
                surface.cells.append(triangle)
                surface.seen.add(id(face))
        return verts

    # First pass finds what is visible, so shadows are only projected where needed.
    verts = visible_cells(base_segments)
    segments = list(base_segments)
    casters = [f for f in faces if f.casts]
    planes = receiving_planes(camera, surfaces, verts)
    for light in lights:
        if solid:
            angle = math.acos(solid_cone_cos(light)) if light.kind == "SPOT" else None
            segments += cone_segments(camera, planes, light, angle) + edge_segments(camera, surfaces, light)
        else:
            segments += cone_segments(camera, planes, light)
        if light.shadows:
            segments += shadow_segments(camera, planes, silhouette_edges(casters, light), light)
    if len(segments) > len(base_segments):
        verts = visible_cells(segments)
    # Slivers too thin to see would have nothing to sample.
    visible = [s for s in surfaces if region_area(verts, s.cells) >= MIN_REGION_AREA]
    painted = paint.apply(context, camera, visible, verts, entries, tracing=colours > 0)
    planes_of = Counter(s.owner for s in visible)
    for surface in visible:
        surface.faceted = planes_of[surface.owner] > FACETED

    tree = face_tree(casters) if casters else None

    # World light is blocked in corners; use one average per surface.
    openness = {id(s): 1.0 for s in visible}
    if ambient.any() and tree is not None:
        for surface in visible:
            openness[id(surface)] = sky_openness(surface, verts, camera, tree)

    def base_linear(surface):
        return surface.material.albedo * ambient * openness[id(surface)] + surface.material.emission

    paints = []
    if paint_under:
        reference_level = reference_light(camera, visible, lights, tree, verts, ambient, openness)
        paints = [s.material.albedo * reference_level + s.material.emission for s in visible]
        # Light is worked out as a share of the paint colour; a channel the paint
        # hardly has still needs a value to take a share of.
        for surface in visible:
            if surface.material.albedo.max() > 1e-3:
                surface.material = replace(surface.material,
                                           albedo=np.maximum(surface.material.albedo, DARKEST_PAINT))
        paints += [s.material.albedo * reference_level + s.material.emission for s in visible]

    # Broad lights go underneath, shaped ones on top.
    lights.sort(key=lambda l: ({"SUN": 0, "POINT": 1, "SPOT": 2}[l.kind], l.name))
    layers, batch = plan_layers(camera, visible, lights, tree, verts, base_linear, solid)

    # Everything goes through the view transform in one go.
    fixed = [ambient] + [base_linear(surface) for surface in visible] + paints
    display = to_display(scene, np.vstack([np.array(fixed)] + batch).astype(np.float32))
    background = display[0]
    base_colors = {id(s): display[1 + i] for i, s in enumerate(visible)}
    paint_colors, divisor = {}, None
    if paint_under:
        count = len(visible)
        paint_colors = {id(s): display[1 + count + i] for i, s in enumerate(visible)}
        divisor = {id(s): np.maximum(display[1 + 2 * count + i], 1 / 255) for i, s in enumerate(visible)}
        base_colors = {key: np.clip(c / divisor[key], 0, 1) for key, c in base_colors.items()}
    cursor = len(fixed)

    def shown(values, surface):
        return values if divisor is None else np.clip(values / divisor[id(surface)], 0, 1)

    defs, light_paths = [], {light.name: [] for light in lights}
    for number, layer in enumerate(layers):
        count = len(layer.samples)
        under, full, coned = (shown(display[cursor + k * count:cursor + (k + 1) * count], layer.surface)
                              for k in range(3))
        cursor += 3 * count
        if layer.grid is not None:
            size = len(layer.grid.rows)
            floor = shown(display[cursor:cursor + size], layer.surface)
            shaded = shown(display[cursor + size:cursor + 2 * size], layer.surface)
            cursor += 2 * size
            element = draw_form(number, layer, under, coned, floor, shaded, camera, verts, defs)
        elif solid:
            element = draw_solid(number, layer, under, full, verts)
        else:
            element = draw_layer(number, layer, under, full, coned, camera, verts, defs)
        if element:
            light_paths[layer.light.name].append(element)

    outputs = output_paths(path, lighting, solid, paint_under)
    bounce_defs, bounce_lines = [], []
    if any(bounced for _, bounced in outputs):
        eevee = scene.render.engine.startswith("BLENDER_EEVEE")
        if eevee and not getattr(scene.eevee, "use_raytracing", True):
            warnings.add("EEVEE has Raytracing turned off, so there is no bounced light to copy. "
                         "Turn it on in Render properties and export again")
        try:
            bounce_defs, bounce_lines = bounce_layers(
                scene, camera, visible, view, entries, lights, tree, verts, base_linear, solid, divisor,
                paint_colors)
        except RuntimeError as error:
            raise ExportError("Could not render the bounced light: %s" % error) from None

    w, h = camera.width, camera.height
    fill = "none" if scene.render.film_transparent else hex_color(background)
    body = ['<g id="BL-Shapes">',
            '<rect id="BL-Frame" x="0" y="0" width="%d" height="%d" fill="%s"/>' % (w, h, fill)]
    shade = []  # the unlit surfaces again, as the bottom of the multiplied group
    for number, surface in enumerate(visible):
        loops = region_loops(verts, surface.cells)
        if not loops:
            continue
        fill = hex_color((paint_colors if paint_under else base_colors)[id(surface)])
        body.append('<path id="%s" fill="%s" fill-rule="evenodd" d="%s"%s/>' % (
            svg_id("BL", "Shape", surface.object_name, number), fill, path_data(loops),
            seam_stroke(surface, fill)))
        if paint_under:
            # Stroked, or the bright paint would glint through between shapes.
            dark = hex_color(base_colors[id(surface)])
            shade.append('<path id="%s" fill="%s" fill-rule="evenodd" d="%s" stroke="%s" stroke-width="0.8" '
                         'stroke-linejoin="round"/>' % (
                             svg_id("BL", "Unlit", surface.object_name, number), dark, path_data(loops), dark))
    body.append("</g>")
    lit = []
    for light in lights:
        if light_paths[light.name]:
            lit.append('<g id="%s" style="mix-blend-mode:screen">' % escape(svg_id("BL", "Light", light.name)))
            lit.extend(light_paths[light.name])
            lit.append("</g>")
    reference = []
    if include_reference:
        reference.append('<g id="BL-Reference" display="none"><image x="0" y="0" width="%d" height="%d" '
                         'xlink:href="data:image/png;base64,%s"/></g>' % (w, h, reference_image(scene)))

    picture_defs, picture_lines = [], []
    if painted is not None:
        levels = None if paint_under else {
            id(s): light_level(camera, s, lights, tree, verts) + ambient * openness[id(s)]
            for s in painted.surfaces}
        picture_defs, picture_lines = picture.layer(
            scene, camera, painted, levels, verts, colours, hex_color, path_data,
            reference_level if paint_under else None)

    for target, bounced in outputs:
        out = ['<?xml version="1.0" encoding="UTF-8"?>',
               '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
               'version="1.1" width="%d" height="%d" viewBox="0 0 %d %d">' % (w, h, w, h),
               "<defs>%s</defs>" % "\n".join(defs + (bounce_defs if bounced else []) + picture_defs)]
        light_lines = lit + (bounce_lines if bounced else [])
        if paint_under:  # paint first, then all the light as one group multiplied over it
            out += body + picture_lines
            out += ['<g id="BL-Shading" style="mix-blend-mode:multiply;isolation:isolate">',
                    '<g id="BL-Unlit">'] + shade + ["</g>"] + light_lines + ["</g>"]
        else:
            out += body + light_lines + picture_lines
        out += reference
        out.append("</svg>")
        write(target, "\n".join(out))
    return sorted(warnings)
