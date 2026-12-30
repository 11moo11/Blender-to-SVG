"""Camera projection, clipping, the 2D planar arrangement and region outlines."""

import math

import numpy as np
from mathutils import Vector
from mathutils.geometry import delaunay_2d_cdt

# Clip planes in homogeneous clip space: dot(plane, (x, y, z, w)) >= 0 is inside.
FRUSTUM = np.array([
    (1, 0, 0, 1), (-1, 0, 0, 1), (0, 1, 0, 1),
    (0, -1, 0, 1), (0, 0, 1, 1), (0, 0, -1, 1)], dtype=float)


class Camera:
    def __init__(self, matrix, width, height):
        self.matrix = np.array(matrix, dtype=float)  # projection @ view
        self.inverse = np.linalg.inv(self.matrix)
        self.width = width
        self.height = height

    def clip_space(self, points):
        p = np.asarray(points, dtype=float).reshape(-1, 3)
        return p @ self.matrix[:, :3].T + self.matrix[:, 3]

    def screen(self, clip):
        ndc = clip[:, :2] / clip[:, 3:4]
        return np.column_stack(((ndc[:, 0] + 1) * 0.5 * self.width, (1 - ndc[:, 1]) * 0.5 * self.height))

    def rays(self, pixels):
        """World-space ray origin and direction for each pixel position (N, 2)."""
        p = np.asarray(pixels, dtype=float).reshape(-1, 2)
        ndc = np.column_stack((2 * p[:, 0] / self.width - 1, 1 - 2 * p[:, 1] / self.height))
        ends = []
        for z in (-1.0, 1.0):
            h = np.column_stack((ndc, np.full(len(p), z), np.ones(len(p))))
            world = h @ self.inverse.T
            ends.append(world[:, :3] / world[:, 3:4])
        direction = ends[1] - ends[0]
        direction /= np.linalg.norm(direction, axis=1, keepdims=True)
        return ends[0], direction

    def on_plane(self, pixels, normal, offset):
        """Where each pixel's ray meets the plane dot(normal, p) = offset, and the distance."""
        origin, direction = self.rays(pixels)
        normal = np.asarray(normal, dtype=float)
        denom = direction @ normal
        denom = np.where(np.abs(denom) < 1e-12, 1e-12, denom)
        t = (offset - origin @ normal) / denom
        return origin + direction * t[:, None], t

    def polygon(self, points):
        """Project a 3D polygon, clipped to the view. Returns (M, 2) pixels or None."""
        verts = list(self.clip_space(points))
        for plane in FRUSTUM:
            if not verts:
                return None
            distance = [float(plane @ v) for v in verts]
            if min(distance) >= 0:
                continue
            kept = []
            for i, a in enumerate(verts):
                b = verts[(i + 1) % len(verts)]
                da, db = distance[i], distance[(i + 1) % len(verts)]
                if da >= 0:
                    kept.append(a)
                if (da >= 0) != (db >= 0):
                    kept.append(a + (b - a) * (da / (da - db)))
            verts = kept
        if len(verts) < 3:
            return None
        return self.screen(np.array(verts))

    def segment(self, a, b):
        projected = self.segments(np.array([a]), np.array([b]))
        return projected[0] if projected else None

    def segments(self, starts, ends, low=None, high=None):
        """Project 3D segments, clipped to the view and to an optional screen box."""
        first, second = self.clip_space(starts), self.clip_space(ends)
        t0, t1 = np.zeros(len(first)), np.ones(len(first))
        visible = np.ones(len(first), dtype=bool)
        for plane in FRUSTUM:
            visible, t0, t1 = _clip(first @ plane, second @ plane, visible, t0, t1)
        keep = visible & (t0 < t1)
        if not keep.any():
            return []
        delta = second[keep] - first[keep]
        a = self.screen(first[keep] + delta * t0[keep, None])
        b = self.screen(first[keep] + delta * t1[keep, None])
        if low is not None:
            t0, t1 = np.zeros(len(a)), np.ones(len(a))
            visible = np.ones(len(a), dtype=bool)
            for axis in (0, 1):
                for sign, limit in ((1, low[axis] - 0.5), (-1, high[axis] + 0.5)):
                    visible, t0, t1 = _clip(sign * (a[:, axis] - limit), sign * (b[:, axis] - limit), visible, t0, t1)
            keep = visible & (t0 < t1)
            delta = (b - a)[keep]
            a, b = a[keep] + delta * t0[keep, None], a[keep] + delta * t1[keep, None]
        return list(np.stack((a, b), axis=1))


def _clip(da, db, visible, t0, t1):
    """One step of clipping segments to the side where the distance is positive."""
    visible = visible & ~((da < 0) & (db < 0))
    change = np.where(da == db, 1.0, da - db)
    crossing = da / change
    t0 = np.where((da < 0) & (db >= 0), np.maximum(t0, crossing), t0)
    t1 = np.where((db < 0) & (da >= 0), np.minimum(t1, crossing), t1)
    return visible, t0, t1


def signed_area(points):
    x, y = points[:, 0], points[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def arrangement(polygons, segments):
    """Cut the plane along every polygon edge and segment.

    Returns vertices (N, 2) and counter-clockwise triangles. Blender can also say
    which input faces cover each triangle, but that is wrong when many faces
    overlap, so visibility is worked out with rays instead.
    """
    verts, edges = [], []
    outlines = [(polygon, True) for polygon in polygons] + [(segment, False) for segment in segments]
    for points, closed in outlines:
        start = len(verts)
        verts.extend(Vector((float(x), float(y))) for x, y in points)
        edges.extend((i, i + 1) for i in range(start, len(verts) - 1))
        if closed:
            edges.append((len(verts) - 1, start))
    out_verts, _, triangles, _, _, _ = delaunay_2d_cdt(verts, edges, [], 0, 1e-3, False)
    points = np.array([(v.x, v.y) for v in out_verts], dtype=float)
    fixed = []
    # Degenerate input can give a face with extra corners: fan it into triangles.
    for tri in (((face[0], face[i], face[i + 1])) for face in triangles for i in range(1, len(face) - 1)):
        a, b, c = (points[i] for i in tri)
        cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        fixed.append(tuple(tri) if cross >= 0 else (tri[0], tri[2], tri[1]))
    return points, fixed


def outline(points, triangles):
    """Closed boundary loops of a set of counter-clockwise triangles."""
    # An edge is on the boundary when no triangle runs along it the other way.
    corners = np.asarray(triangles, dtype=np.int64)
    edges = np.concatenate((corners[:, (0, 1)], corners[:, (1, 2)], corners[:, (2, 0)]))
    count = len(points)
    forward = np.sort(edges[:, 0] * count + edges[:, 1])
    backward = edges[:, 1] * count + edges[:, 0]
    boundary = forward[np.minimum(np.searchsorted(forward, backward), len(forward) - 1)] != backward
    following = {}
    for a, b in edges[boundary].tolist():
        following.setdefault(a, []).append(b)
    loops = []
    # Walk a fixed list: repeatedly asking a shrinking dict for its first key is slow.
    for start in list(following):
        while start in following:
            loop, current = [start], start
            while True:
                options = following.get(current)
                if not options:
                    break
                nxt = options.pop()
                if not options:
                    del following[current]
                if nxt == start:
                    break
                loop.append(nxt)
                current = nxt
            loop = _simplify(points[loop])
            if len(loop) >= 3:
                loops.append(loop)
    return loops


def grow(loop, amount):
    """Move an outline outward. Loops run with the filled side on their left."""
    edge = np.roll(loop, -1, axis=0) - loop
    edge /= np.maximum(np.hypot(edge[:, 0], edge[:, 1]), 1e-9)[:, None]
    normal = np.column_stack((edge[:, 1], -edge[:, 0]))
    before = np.roll(normal, 1, axis=0)
    spread = np.maximum(1 + np.sum(normal * before, axis=1), 0.5)  # limits sharp corners
    return loop + (normal + before) / spread[:, None] * amount


def _simplify(loop, tolerance=0.02):
    """Drop points that sit on a straight line between their neighbours."""
    keep = loop.tolist()
    i = 0
    while len(keep) > 3 and i < len(keep):
        ax, ay = keep[i - 1]
        bx, by = keep[i]
        cx, cy = keep[(i + 1) % len(keep)]
        dx, dy = cx - ax, cy - ay
        length = math.hypot(dx, dy)
        if length > 1e-9:
            distance = abs(dx * (by - ay) - dy * (bx - ax)) / length
        else:
            distance = math.hypot(bx - ax, by - ay)
        if distance < tolerance:
            del keep[i]
        else:
            i += 1
    return np.array(keep)


def crossing_segment(points_a, normal_a, points_b, normal_b):
    """The 3D line where two faces pass through each other, or None."""
    direction = normal_a.cross(normal_b)
    if direction.length < 1e-6:
        return None
    direction.normalize()

    def intervals(points, normal, other_point):
        heights = [(p - other_point).dot(normal) for p in points]
        if min(heights) > -1e-5 or max(heights) < 1e-5:
            return [], None
        hits = []
        for i, a in enumerate(points):
            j = (i + 1) % len(points)
            if (heights[i] > 0) != (heights[j] > 0):
                p = a.lerp(points[j], heights[i] / (heights[i] - heights[j]))
                hits.append((p.dot(direction), p))
        hits.sort(key=lambda h: h[0])
        return [(hits[k], hits[k + 1]) for k in range(0, len(hits) - 1, 2)], hits

    first, _ = intervals(points_a, normal_b, points_b[0])
    second, _ = intervals(points_b, normal_a, points_a[0])
    result = []
    for a0, a1 in first:
        for b0, b1 in second:
            low = a0 if a0[0] > b0[0] else b0
            high = a1 if a1[0] < b1[0] else b1
            if high[0] - low[0] > 1e-5:
                result.append((low[1], high[1]))
    return result


def inside(points, loops):
    """Which (N, 2) points lie inside outline loops, by the even-odd rule."""
    result = np.zeros(len(points), dtype=bool)
    x, y = points[:, 0:1], points[:, 1:2]
    for loop in loops:
        a = np.asarray(loop, float)
        b = np.roll(a, -1, axis=0)
        crosses = (a[:, 1] > y) != (b[:, 1] > y)
        height = np.where(b[:, 1] == a[:, 1], 1.0, b[:, 1] - a[:, 1])
        where = a[:, 0] + (y - a[:, 1]) / height * (b[:, 0] - a[:, 0])
        result ^= (np.sum(crosses & (x < where), axis=1) % 2).astype(bool)
    return result


def raster(corners, width, height):
    """For each pixel, which of the (N, 3, 2) triangles holds its centre, or -1."""
    labels = np.full((height, width), -1, dtype=np.int64)
    for number, (a, b, c) in enumerate(corners):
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
        labels[y0:y1 + 1, x0:x1 + 1][inside] = number
    return labels
