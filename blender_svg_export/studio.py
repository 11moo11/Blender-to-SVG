"""A temporary scene to render in, for measuring what materials look like."""

import os
import tempfile

import bpy
import numpy as np


class Studio:
    """An empty Cycles scene with a transparent background.

    Whatever is made through `keep` is removed again on the way out, so the
    user's file is left as it was.
    """

    def __init__(self, context):
        self.context = context
        self.made = []

    def keep(self, collection, block):
        self.made.append((collection, block))
        return block

    def __enter__(self):
        scene = self.scene = self.keep(bpy.data.scenes, bpy.data.scenes.new("svgle_studio"))
        scene.frame_set(self.context.scene.frame_current)

        settings = scene.render
        settings.engine = "CYCLES"
        scene.cycles.use_denoising = False
        scene.cycles.use_adaptive_sampling = False
        scene.cycles.transparent_max_bounces = 32
        settings.film_transparent = True
        settings.resolution_percentage = 100
        settings.use_compositing = settings.use_sequencer = False
        output = settings.image_settings
        if hasattr(output, "media_type"):
            output.media_type = "IMAGE"
        output.file_format = "OPEN_EXR"
        output.color_mode, output.color_depth = "RGBA", "32"
        return self

    def __exit__(self, *error):
        for collection, block in reversed(self.made):
            collection.remove(block)

    def add(self, name, data, matrix):
        """An object in the studio."""
        obj = self.keep(bpy.data.objects, bpy.data.objects.new(name, data))
        obj.matrix_world = matrix
        self.scene.collection.objects.link(obj)
        return obj

    def clear_material(self):
        """A material that cannot be seen."""
        material = self.keep(bpy.data.materials, bpy.data.materials.new("svgle_clear"))
        material.use_nodes = True
        nodes = material.node_tree.nodes
        nodes.clear()
        shader = nodes.new("ShaderNodeBsdfTransparent")
        output = nodes.new("ShaderNodeOutputMaterial")
        material.node_tree.links.new(shader.outputs[0], output.inputs["Surface"])
        return material

    def photograph(self, width, height):
        """Render as (height, width, 4) linear, premultiplied colour, bottom row first."""
        settings = self.scene.render
        settings.resolution_x, settings.resolution_y = int(width), int(height)
        with tempfile.TemporaryDirectory() as folder:
            settings.filepath = os.path.join(folder, "studio.exr")
            bpy.ops.render.render(write_still=True, scene=self.scene.name)
            image = bpy.data.images.load(settings.filepath)
            pixels = np.empty(int(width) * int(height) * 4, np.float32)
            image.pixels.foreach_get(pixels)
            bpy.data.images.remove(image)
        return pixels.reshape(int(height), int(width), 4)
