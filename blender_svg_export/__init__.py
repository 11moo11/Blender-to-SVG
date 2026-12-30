"""Export the active camera view as a layered SVG with gradient or solid lighting."""

bl_info = {
    "name": "SVG Light Export",
    "version": (0, 13, 4),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > SVG Export",
    "description": "Camera view to layered SVG with gradient or solid lighting",
    "category": "Import-Export",
}

import os
import time

import bpy

from . import exporter, updater


LIGHTING = [
    ("DIRECT", "Direct", "Only light that travels straight from a lamp. Quick and crisp"),
    ("BOUNCED", "Bounced", "Also light reflected between surfaces. Renders with Cycles, so it takes longer"),
    ("BOTH", "Both", "Write one SVG of each"),
]


FILL = [
    ("GRADIENT", "Gradients", "Light fades across each shape, as it does in the render"),
    ("SOLID", "Solid", "One flat colour for each light on each shape, the average, with hard edges"),
]


class SVGLE_Settings(bpy.types.PropertyGroup):
    filepath: bpy.props.StringProperty(
        name="File", subtype="FILE_PATH", default="//camera_view.svg",
        description="Where the SVG is written. Keep the same path to sync into Illustrator")
    lighting: bpy.props.EnumProperty(name="Lighting", items=LIGHTING, default="DIRECT")
    fill: bpy.props.EnumProperty(name="Fill", items=FILL, default="GRADIENT")
    trace_pictures: bpy.props.BoolProperty(
        name="Trace textures", default=True,
        description="Add a layer on top that traces the detail of textures and pictures into shapes. "
                    "It works over the colour and light layers; hide it for flat colours")
    paint_under: bpy.props.BoolProperty(
        name="Paint underneath", default=True,
        description="Put plain paint colours at the bottom and all the lighting in one group "
                    "set to Multiply above them. Unticked, the light layers are added on top "
                    "of dark shapes instead, saved to an _ontop file")
    colours: bpy.props.IntProperty(
        name="Colours", default=10, min=2, max=40,
        description="How many colours each textured object is traced in")
    include_reference: bpy.props.BoolProperty(
        name="Include render", default=False,
        description="Render the frame and put it in the SVG as a hidden reference image")


class SVGLE_OT_export(bpy.types.Operator):
    bl_idname = "svgle.export"
    bl_label = "Export SVG"
    bl_description = "Write what the active camera sees to a layered SVG"

    def execute(self, context):
        settings = context.scene.svg_light_export
        path = bpy.path.abspath(settings.filepath)
        if settings.filepath.startswith("//") and not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend file first, or choose a full file path")
            return {"CANCELLED"}
        start = time.time()
        try:
            warnings = exporter.export(context, path, settings.include_reference, settings.lighting,
                                       settings.fill == "SOLID",
                                       settings.colours if settings.trace_pictures else 0,
                                       settings.paint_under)
        except exporter.ExportError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for text in warnings:
            self.report({"WARNING"}, text)
        written = exporter.output_paths(path, settings.lighting, settings.fill == "SOLID",
                                        settings.paint_under)
        names = " and ".join(os.path.basename(p) for p, _ in written)
        self.report({"INFO"}, "Exported %s in %.1fs" % (names, time.time() - start))
        return {"FINISHED"}


class SVGLE_PT_panel(bpy.types.Panel):
    bl_label = "SVG Export"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "SVG Export"

    def draw(self, context):
        settings = context.scene.svg_light_export
        layout = self.layout
        layout.prop(settings, "filepath")

        layout.label(text="Lighting to export:")
        layout.row().prop(settings, "lighting", expand=True)
        layout.label(text="Fill:")
        layout.row().prop(settings, "fill", expand=True)
        solid = settings.fill == "SOLID"
        outputs = layout.box().column(align=True)
        outputs.label(text="This will write:")
        for path, bounced in exporter.output_paths(settings.filepath or "//", settings.lighting, solid,
                                                   settings.paint_under):
            name = os.path.basename(path.replace("//", "", 1))
            kind = ("bounced" if bounced else "direct") + (", solid" if solid else "")
            outputs.label(text="%s  (%s)" % (name, kind), icon="FILE")
        if settings.lighting != "DIRECT":
            outputs.label(text="Blender pauses while it renders", icon="TIME")

        layout.prop(settings, "paint_under")
        layout.prop(settings, "trace_pictures")
        if settings.trace_pictures:
            layout.prop(settings, "colours")
        layout.prop(settings, "include_reference")
        button = layout.row()
        button.scale_y = 1.4
        button.operator(SVGLE_OT_export.bl_idname, icon="EXPORT",
                        text="Export 2 SVGs" if settings.lighting == "BOTH" else "Export SVG")
        self.layout.separator()
        if updater.update_available:
            self.layout.label(text="An update is available", icon="INFO")
        self.layout.operator(updater.SVGLE_OT_update.bl_idname, icon="FILE_REFRESH")


CLASSES = (SVGLE_Settings, SVGLE_OT_export, SVGLE_PT_panel)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.svg_light_export = bpy.props.PointerProperty(type=SVGLE_Settings)
    updater.register()


def unregister():
    updater.unregister()
    del bpy.types.Scene.svg_light_export
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
