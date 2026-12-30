"""Read geometry, materials, lights and colour management out of a Blender scene."""

import math
import os
import tempfile
from dataclasses import dataclass

import bpy
import numpy as np
from mathutils import Vector

MESHABLE = {"MESH", "CURVE", "FONT", "SURFACE", "META"}
STRAY = 0.002  # a flat face smaller than this share of a curved mesh belongs to the curve
MOSTLY_CURVED = 0.7
CURVED = 0.99996  # a corner normal half a degree off its face means smooth shading
# Where each kind of shader takes its colour from.
COLOUR_INPUTS = {"BSDF_PRINCIPLED": "Base Color", "BSDF_METALLIC": "Base Color", "EMISSION": "Color",
                 "BSDF_DIFFUSE": "Color", "BSDF_GLOSSY": "Color", "BSDF_ANISOTROPIC": "Color",
                 "BSDF_GLASS": "Color", "BSDF_REFRACTION": "Color", "BSDF_TRANSLUCENT": "Color",
                 "BSDF_TOON": "Color", "BSDF_SHEEN": "Color", "BSDF_VELVET": "Color",
                 "SUBSURFACE_SCATTERING": "Color"}


@dataclass
class Material:
    name: str
    albedo: np.ndarray  # linear RGB that lights multiply
    emission: np.ndarray  # linear RGB added regardless of lights
    see_through: bool = False  # may have parts that let the view and light past
    sheen: float = 0.0  # what a Principled shader adds under plain white light
    textured: bool = False  # its colour has to be measured from a picture
    glows: bool = False  # and it gives off light of its own
    pictured: bool = False  # something is painted on it, worth tracing


@dataclass
class Face:
    object_name: str
    owner: int  # one per object instance
    material: Material
    points: list  # world-space Vectors
    normal: Vector
    edge_keys: list  # the mesh vertices joining each point to the next
    draws: bool
    casts: bool
    normals: list = None  # one per point, only where Blender shades the face as curved
    source: tuple = None  # (mesh copy, object colour, world matrix), only for materials to be rendered
    stray: bool = False  # a lone flat face in a curved mesh, shaded along with its neighbours


@dataclass
class Light:
    name: str
    kind: str  # POINT, SPOT or SUN
    position: Vector
    direction: Vector  # where the light points
    color: np.ndarray
    power: float
    cos_half: float = -1.0
    spot_smooth: float = 0.0
    half_angle: float = math.pi
    matrix: object = None
    shadows: bool = True


def shader_nodes(tree):
    """The nodes that feed the material's output, including all inside any node groups."""
    waiting = [n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output][:1]
    seen = set()
    while waiting:
        node = waiting.pop()
        if node.as_pointer() in seen:
            continue
        seen.add(node.as_pointer())
        yield node
        if node.type == "GROUP" and node.node_tree:
            waiting.extend(node.node_tree.nodes)
        waiting.extend(link.from_node for socket in node.inputs for link in socket.links)


def can_be_see_through(mat):
    """Whether any of a material might not be solid."""
    if mat is None or not mat.node_tree:
        return False
    for node in shader_nodes(mat.node_tree):
        if node.type in {"BSDF_TRANSPARENT", "BSDF_GLASS"}:
            return True
        if node.type == "BSDF_PRINCIPLED":
            alpha, glass = node.inputs["Alpha"], node.inputs["Transmission Weight"]
            if alpha.is_linked or alpha.default_value < 0.999 or glass.is_linked or glass.default_value > 0.5:
                return True
    return False


def sheen_of(mat):
    """How much white a Principled shader reflects on top of its colour, seen head on."""
    for node in shader_nodes(mat.node_tree):
        if node.type == "BSDF_PRINCIPLED":
            def value(name, assumed):
                socket = node.inputs[name]
                return assumed if socket.is_linked else socket.default_value
            strength = 0.08 * value("Specular IOR Level", 0.5) * (1 - value("Metallic", 0.0))
            return strength - 0.026 * value("Roughness", 0.5) ** 3 * strength / 0.04
    return 0.0


def paint_of(mat, surface):
    """(colour needs measuring, gives off light, has something painted on it)."""
    if mat.node_tree is None:
        return False, False, False
    shaders = [n for n in shader_nodes(mat.node_tree) if n.type in COLOUR_INPUTS]
    if not shaders:
        return False, False, False
    linked = glows = False
    for node in shaders:
        linked |= node.inputs[COLOUR_INPUTS[node.type]].is_linked
        if node.type == "EMISSION":
            glows = True
        elif node.type == "BSDF_PRINCIPLED":
            strength = node.inputs["Emission Strength"]
            if strength.is_linked or strength.default_value > 0:
                glows = True
                linked |= node.inputs["Emission Color"].is_linked or strength.is_linked
    # Mixes and node groups cannot be read from the nodes either.
    plain = {"EMISSION", "BSDF_DIFFUSE", "BSDF_PRINCIPLED"}
    return linked or surface is None or surface.type not in plain, glows, linked


def material_info(mat, warnings):
    if mat is None:
        return Material("default", np.full(3, 0.8), np.zeros(3))
    albedo = np.array(mat.diffuse_color[:3])
    emission = np.zeros(3)
    see_through = can_be_see_through(mat)
    sheen = sheen_of(mat) if see_through else 0.0
    node = None
    if mat.node_tree:
        outputs = [n for n in mat.node_tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output]
        if outputs and outputs[0].inputs["Surface"].is_linked:
            node = outputs[0].inputs["Surface"].links[0].from_node
    textured, glows, pictured = paint_of(mat, node) if node is not None else (False, False, False)
    if textured or see_through:
        warnings = set()  # its colour is taken from a render, not read from the nodes

    def color_of(socket):
        if socket.is_linked:
            warnings.add("Material '%s' uses a texture or node colour; its viewport colour is used" % mat.name)
            return np.array(mat.diffuse_color[:3])
        return np.array(socket.default_value[:3])

    if node is None:
        pass
    elif node.type == "EMISSION":
        albedo = np.zeros(3)
        emission = color_of(node.inputs["Color"]) * node.inputs["Strength"].default_value
    elif node.type == "BSDF_DIFFUSE":
        albedo = color_of(node.inputs["Color"])
    elif node.type == "BSDF_PRINCIPLED":
        albedo = color_of(node.inputs["Base Color"])
        strength = node.inputs["Emission Strength"].default_value
        if strength > 0:
            emission = color_of(node.inputs["Emission Color"]) * strength
    else:
        warnings.add("Material '%s' has an unsupported shader; its viewport colour is used" % mat.name)
    return Material(mat.name, albedo, emission, see_through, sheen, textured, glows, pictured)


def _newell_normal(points):
    normal = Vector((0.0, 0.0, 0.0))
    for a, b in zip(points, points[1:] + points[:1]):
        normal.x += (a.y - b.y) * (a.z + b.z)
        normal.y += (a.z - b.z) * (a.x + b.x)
        normal.z += (a.x - b.x) * (a.y + b.y)
    return normal.normalized() if normal.length > 1e-12 else None


def _is_flat(points):
    normal = _newell_normal(points)
    if normal is None or len(points) < 4:
        return True
    centre = sum(points, Vector()) / len(points)
    size = max((p - centre).length for p in points)
    return max(abs((p - centre).dot(normal)) for p in points) <= size * 1e-4


def renderable_objects(collection, found=None):
    """Objects reachable through at least one collection that is enabled for rendering."""
    found = set() if found is None else found
    if not collection.hide_render:
        found.update(o for o in collection.objects if not o.hide_render)
        for child in collection.children:
            renderable_objects(child, found)
    return found


def keep_mesh(obj, mesh, copies):
    """A lasting copy of an evaluated mesh, one for all instances that look the same."""
    looks = np.empty(len(mesh.vertices) * 3, np.float32)
    mesh.vertices.foreach_get("co", looks)
    looks = [looks.tobytes()]
    for layer in mesh.uv_layers:
        uv = np.empty(len(mesh.loops) * 2, np.float32)
        layer.uv.foreach_get("vector", uv)
        looks.append(uv.tobytes())
    materials = [slot.material.original if slot.material else None for slot in obj.material_slots]
    key = (len(mesh.polygons), tuple(looks), tuple(m.name_full if m else "" for m in materials))
    if key not in copies:
        copy = mesh.copy()
        for i, material in enumerate(materials):
            if i < len(copy.materials):
                copy.materials[i] = material
            else:
                copy.materials.append(material)
        copies[key] = (copy, tuple(obj.color))
    return copies[key]


def collect_faces(depsgraph, warnings, copies):
    """Faces of everything renderable.

    Meshes that will need rendering, to be cut out or to measure their colour,
    are also copied into `copies`.
    """
    faces = []
    materials = {}
    owner = 0
    renderable = renderable_objects(depsgraph.scene.collection)
    for instance in depsgraph.object_instances:
        obj = instance.object
        if obj.type not in MESHABLE:
            continue
        if not instance.is_instance and not instance.show_self:
            continue
        source = instance.parent if instance.is_instance and instance.parent else obj
        if source.original not in renderable:
            continue
        draws = bool(obj.visible_camera)
        casts = bool(obj.visible_shadow)
        matrix = instance.matrix_world.copy()
        try:
            mesh = obj.to_mesh()
        except RuntimeError:
            continue
        if mesh is None:
            continue
        owner += 1
        kept = None
        coords = [matrix @ v.co for v in mesh.vertices]
        slots = obj.material_slots
        mesh.calc_loop_triangles()
        triangles = {}
        for triangle in mesh.loop_triangles:
            triangles.setdefault(triangle.polygon_index, []).append((list(triangle.vertices), list(triangle.loops)))
        turn = matrix.to_3x3().inverted_safe().transposed()
        corner_normals = mesh.corner_normals
        # Smooth, sharp and custom normals all show up in the corner normals.
        bent = [any(corner_normals[i].vector.dot(p.normal) < CURVED for i in p.loop_indices) for p in mesh.polygons]
        # Scanned and sculpted meshes have small flat faces here and there. Taken
        # as walls of their own, they show as pale or dark chips.
        sizes = [p.area for p in mesh.polygons]
        small = STRAY * sum(sizes) if sum(bent) > MOSTLY_CURVED * len(bent) else 0.0
        for polygon in mesh.polygons:
            corners = list(polygon.vertices)
            index = polygon.material_index
            mat = slots[index].material if index < len(slots) else None
            key = mat.name_full if mat else ""
            if key not in materials:
                materials[key] = material_info(mat.original if mat else None, warnings)
            stray = not bent[polygon.index] and sizes[polygon.index] < small
            curved = bent[polygon.index] or stray
            # A bent or curved face is not one plane: use the triangles Blender renders.
            if not curved and _is_flat([coords[i] for i in corners]):
                pieces = [(corners, None)]
            else:
                pieces = triangles.get(polygon.index, [])
            for piece, loops in pieces:
                points = [coords[i] for i in piece]
                normal = _newell_normal(points)
                if normal is None:
                    continue
                normals = None
                if curved:
                    normals = [(turn @ corner_normals[i].vector).normalized() for i in loops]
                    if sum(normals, Vector()).dot(normal) < 0:  # mirrored object
                        normals = [-n for n in normals]
                keys = [frozenset((a, b)) for a, b in zip(piece, piece[1:] + piece[:1])]
                source = None
                if materials[key].see_through or materials[key].textured:
                    kept = kept or keep_mesh(obj, mesh, copies)
                    source = (*kept, matrix)
                faces.append(Face(obj.name, owner, materials[key], points, normal, keys, draws, casts,
                                  normals, source, stray))
        obj.to_mesh_clear()
    return faces


def collect_lights(depsgraph, warnings):
    lights = []
    renderable = renderable_objects(depsgraph.scene.collection)
    for instance in depsgraph.object_instances:
        obj = instance.object
        source = instance.parent if instance.is_instance and instance.parent else obj
        if obj.type != "LIGHT" or source.original not in renderable:
            continue
        data = obj.data
        if data.type == "AREA":
            warnings.add("Area light '%s' is not supported yet and was skipped" % obj.name)
            continue
        matrix = instance.matrix_world.copy()
        color = np.array(data.color[:3])
        if getattr(data, "use_temperature", False):
            color = color * np.array(data.temperature_color[:3])
        power = data.energy * 2.0 ** getattr(data, "exposure", 0.0)
        light = Light(
            name=obj.name, kind=data.type, position=matrix.translation.copy(),
            direction=(matrix.to_3x3() @ Vector((0, 0, -1))).normalized(),
            color=color, power=power, matrix=matrix, shadows=data.use_shadow)
        if data.type == "SPOT":
            light.half_angle = data.spot_size * 0.5
            light.cos_half = math.cos(light.half_angle)
            blend = max((1.0 - light.cos_half) * data.spot_blend, 1e-6)
            light.spot_smooth = 1.0 / blend
        lights.append(light)
    return lights


def world_radiance(scene, warnings):
    world = scene.world
    if world is None:
        return np.zeros(3)
    tree = world.node_tree
    if tree:
        for node in tree.nodes:
            if node.type == "BACKGROUND" and node.outputs[0].is_linked:
                color = node.inputs["Color"]
                if color.is_linked:
                    warnings.add("The world uses a texture; a flat world colour is used instead")
                    return np.array(world.color[:3])
                return np.array(color.default_value[:3]) * node.inputs["Strength"].default_value
    return np.array(world.color[:3])


def to_display(scene, linear):
    """Run linear RGB values (N, 3) through the scene's view transform. Returns sRGB 0..1."""
    count = len(linear)
    width = 1024
    height = (count + width - 1) // width
    pixels = np.ones((height * width, 4), dtype=np.float32)
    pixels[:count, :3] = linear
    image = bpy.data.images.new("svgle_lut", width, height, alpha=True, float_buffer=True)
    image.pixels.foreach_set(pixels.ravel())

    settings = scene.render.image_settings
    saved = (settings.file_format, settings.color_mode, settings.color_depth, scene.render.dither_intensity)
    saved_media = getattr(settings, "media_type", None)
    path = os.path.join(tempfile.mkdtemp(), "lut.png")
    loaded = None
    try:
        if saved_media is not None:
            settings.media_type = "IMAGE"
        settings.file_format = "PNG"
        settings.color_mode = "RGB"
        settings.color_depth = "16"
        scene.render.dither_intensity = 0.0
        image.save_render(path, scene=scene)
        loaded = bpy.data.images.load(path)
        loaded.colorspace_settings.name = "Non-Color"
        result = np.empty(height * width * 4, dtype=np.float32)
        loaded.pixels.foreach_get(result)
    finally:
        if saved_media is not None:
            settings.media_type = saved_media
        settings.file_format, settings.color_mode, settings.color_depth, scene.render.dither_intensity = saved
        bpy.data.images.remove(image)
        if loaded:
            bpy.data.images.remove(loaded)
        if os.path.exists(path):
            os.remove(path)
        os.rmdir(os.path.dirname(path))
    return result.reshape(-1, 4)[:count, :3].astype(np.float64)
