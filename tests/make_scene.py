"""A small stage: floor, back wall, flat cut-out shapes, one spot and one point light."""

import math

import bpy
import numpy as np
from mathutils import Vector


def material(name, color):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    nodes.clear()
    shader = nodes.new("ShaderNodeBsdfDiffuse")
    shader.inputs["Color"].default_value = (*color, 1)
    output = nodes.new("ShaderNodeOutputMaterial")
    mat.node_tree.links.new(shader.outputs[0], output.inputs["Surface"])
    return mat


def shape(name, points, mat):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, [], [list(range(len(points)))])
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def aim(obj, target):
    obj.rotation_euler = (Vector(target) - obj.location).to_track_quat("-Z", "Y").to_euler()


def light(name, kind, location, color, energy, target=None, **settings):
    data = bpy.data.lights.new(name, kind)
    data.color, data.energy = color, energy
    data.shadow_soft_size = 0.0
    for key, value in settings.items():
        setattr(data, key, value)
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    bpy.context.collection.objects.link(obj)
    if target:
        aim(obj, target)
    return obj


def build(view_transform="Standard"):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    paper = material("paper", (0.75, 0.55, 0.3))
    red = material("red", (0.6, 0.04, 0.02))
    ink = material("ink", (0.02, 0.02, 0.03))
    teal = material("teal", (0.03, 0.25, 0.3))

    shape("floor", [(-7, -6, 0), (7, -6, 0), (7, 3, 0), (-7, 3, 0)], paper)
    shape("wall", [(-7, 3, 0), (7, 3, 0), (7, 3, 7), (-7, 3, 7)], teal)
    # A jagged cut-out arm, a concave star and a leaning triangle.
    shape("arm", [(x, 0.5, z) for x, z in (
        (-2.6, 0), (-1.5, 0), (-1.3, 1.6), (-0.4, 2.6), (-0.7, 2.9), (-1.2, 2.4), (-1.2, 3.4),
        (-1.6, 3.4), (-1.7, 2.4), (-2.0, 3.2), (-2.4, 3.0), (-2.1, 2.1), (-2.9, 2.4), (-3.0, 2.0),
        (-2.4, 1.5))], ink)
    star = []
    for i in range(10):
        radius = 0.9 if i % 2 == 0 else 0.4
        angle = math.pi / 2 + i * math.pi / 5
        star.append((1.6 + radius * math.cos(angle), 1.2, 2.3 + radius * math.sin(angle)))
    shape("star", star, red)
    shape("triangle", [(0.4, -0.8, 0), (2.4, -0.4, 0), (1.5, -0.3, 1.7)], red)

    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    camera.location = (0, -10, 3.6)
    camera.data.lens = 45
    scene.collection.objects.link(camera)
    aim(camera, (0, 1, 1.7))
    scene.camera = camera

    light("Spot", "SPOT", (-3.5, -3.5, 5.5), (1.0, 0.86, 0.6), 1800, target=(-0.8, 1.2, 0.8),
          spot_size=math.radians(48), spot_blend=0.35)
    light("Point", "POINT", (3.2, 0.2, 3.0), (0.55, 0.75, 1.0), 320)

    world = bpy.data.worlds.new("world")
    scene.world = world
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (0.04, 0.035, 0.06, 1)
    background.inputs["Strength"].default_value = 1.0

    scene.render.resolution_x, scene.render.resolution_y = 1200, 800
    scene.view_settings.view_transform = view_transform
    scene.render.dither_intensity = 0.0
    # Direct light only, which is what the exporter reproduces.
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 64
    scene.cycles.use_denoising = False
    scene.cycles.max_bounces = 0
    scene.cycles.diffuse_bounces = 0
    return scene


def build_monkey():
    """A monkey head joined to a floor and wall, under a hard, narrow spotlight.

    Its hundreds of overlapping and bent faces once broke the export completely.
    """
    scene = build()
    for obj in list(scene.collection.all_objects):
        if obj.type != "CAMERA":
            bpy.data.objects.remove(obj)
    bpy.ops.mesh.primitive_monkey_add(size=2, location=(-1.6, 2.0, 0.8), rotation=(-0.5, 0.2, 0.5))
    monkey = bpy.context.object
    plain = material("plain", (0.8, 0.8, 0.8))
    monkey.data.materials.append(plain)
    floor = shape("floor", [(-12, -12, 0), (12, -12, 0), (12, 3, 0), (-12, 3, 0)], plain)
    wall = shape("wall", [(-12, 3, 0), (12, 3, 0), (12, 3, 12), (-12, 3, 12)], plain)
    bpy.ops.object.select_all(action="DESELECT")
    for obj in (monkey, floor, wall):
        obj.select_set(True)
    bpy.context.view_layer.objects.active = monkey
    bpy.ops.object.join()
    scene.camera.location = (2.5, -7, 3.5)
    aim(scene.camera, (0, 1.8, 0.7))
    light("Spot", "SPOT", (1.0, -3, 5), (1, 1, 1), 1800, target=(0.6, 2.2, 0.3),
          spot_size=math.radians(35), spot_blend=0.15)
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.05, 0.05, 0.05, 1)
    scene.render.resolution_x, scene.render.resolution_y = 1920, 1080
    return scene


def build_smooth():
    """Smooth-shaded shapes, which must come out as smooth gradients, not facets."""
    scene = build()
    for obj in list(scene.collection.all_objects):
        if obj.type != "CAMERA":
            bpy.data.objects.remove(obj)
    plain = material("plain", (0.75, 0.75, 0.72))
    red = material("red", (0.7, 0.12, 0.08))
    shape("floor", [(-12, -12, 0), (12, -12, 0), (12, 3, 0), (-12, 3, 0)], plain)
    shape("wall", [(-12, 3, 0), (12, 3, 0), (12, 3, 14), (-12, 3, 14)], plain)

    def finish(mat):
        bpy.context.object.data.materials.append(mat)
        for polygon in bpy.context.object.data.polygons:
            polygon.use_smooth = True

    bpy.ops.mesh.primitive_uv_sphere_add(radius=1.0, location=(-2.0, 0.8, 1.0))
    finish(red)
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0.4, 0.4, 1.3))
    modifier = bpy.context.object.modifiers.new("round", "SUBSURF")
    modifier.levels = modifier.render_levels = 2
    bpy.context.object.scale = (0.9, 0.9, 3.2)
    finish(plain)
    scene.camera.location = (0.2, -9, 3.2)
    aim(scene.camera, (0.0, 1.2, 1.4))
    scene.camera.data.lens = 55
    light("Spot", "SPOT", (-3.6, -3.2, 3.6), (1.0, 0.95, 0.4), 3500, target=(0.8, 2.0, 1.0),
          spot_size=math.radians(50), spot_blend=0.15)
    light("Fill", "POINT", (3.5, -1.0, 2.5), (0.2, 0.5, 1.0), 150)
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.04, 0.04, 0.045, 1)
    scene.render.resolution_x, scene.render.resolution_y = 1280, 800
    return scene


def build_cutout():
    """A card cut out by its picture's alpha, in front of the stage."""
    scene = build()
    size = 256
    y, x = np.mgrid[0:size, 0:size] / size - 0.5
    ring = np.hypot(x, y)
    body = (np.abs(x) < 0.45) & (np.abs(y) < 0.32)
    solid = body & ~((ring > 0.14) & (ring < 0.22))
    pixels = np.zeros((size, size, 4), np.float32)
    pixels[..., :3] = (0.8, 0.55, 0.1)
    pixels[..., 3] = solid
    picture = bpy.data.images.new("card", size, size, alpha=True)
    picture.pixels.foreach_set(pixels.ravel())
    picture.pack()

    # Diffuse mixed with Transparent by the picture's alpha: no highlights to
    # leave out, so the export can be held closely against the render.
    mat = bpy.data.materials.new("card")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    nodes.clear()
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = picture
    clear = nodes.new("ShaderNodeBsdfTransparent")
    diffuse = nodes.new("ShaderNodeBsdfDiffuse")
    mix = nodes.new("ShaderNodeMixShader")
    output = nodes.new("ShaderNodeOutputMaterial")
    link = mat.node_tree.links.new
    link(texture.outputs["Color"], diffuse.inputs["Color"])
    link(texture.outputs["Alpha"], mix.inputs["Fac"])
    link(clear.outputs[0], mix.inputs[1])
    link(diffuse.outputs[0], mix.inputs[2])
    link(mix.outputs[0], output.inputs["Surface"])

    bpy.ops.mesh.primitive_plane_add(size=3.6, location=(-0.3, -0.8, 1.9), rotation=(math.radians(90), 0, 0))
    card = bpy.context.object
    card.name = "card"
    card.data.materials.append(mat)
    return scene


def build_textured():
    """The stage with every colour painted by a mottled image, under a strong,
    pulled-down exposure. Textured surfaces must keep their colours.
    """
    scene = build()
    rng = np.random.default_rng(5)
    noise = np.repeat(np.repeat(rng.uniform(0.4, 1.6, (32, 32)), 8, 0), 8, 1)
    for mat in bpy.data.materials:
        shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_DIFFUSE")
        color = np.array(shader.inputs["Color"].default_value[:3])
        linear = np.clip(color * noise[..., None], 0, 1)
        stored = np.where(linear <= 0.0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - 0.055)
        pixels = np.ones(noise.shape + (4,), np.float32)
        pixels[..., :3] = stored
        picture = bpy.data.images.new(mat.name, noise.shape[1], noise.shape[0], alpha=True)
        picture.pixels.foreach_set(pixels.ravel())
        picture.pack()
        texture = mat.node_tree.nodes.new("ShaderNodeTexImage")
        texture.image = picture
        mat.node_tree.links.new(texture.outputs["Color"], shader.inputs["Color"])

    for obj in scene.collection.all_objects:
        if obj.type != "MESH":
            continue
        mesh = obj.data
        points = np.array([mesh.vertices[loop.vertex_index].co for loop in mesh.loops])
        across, up = np.ptp(points, axis=0).argsort()[::-1][:2]
        uv = points[:, (across, up)]
        uv = (uv - uv.min(axis=0)) / np.ptp(uv, axis=0)
        mesh.uv_layers.new().uv.foreach_set("vector", uv.astype(np.float32).ravel())

    for obj in scene.collection.all_objects:
        if obj.type == "LIGHT":
            obj.data.energy *= 2 ** 4.22
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Low Contrast"
    scene.view_settings.exposure = -4.22
    return scene
