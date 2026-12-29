"""Export the active camera view as a layered SVG with gradient lighting."""

bl_info = {
    "name": "SVG Light Export",
    "version": (0, 2, 2),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > SVG Export",
    "description": "Camera view to layered SVG with gradient lighting",
    "category": "Import-Export",
}

import time

import bpy

from . import exporter, updater


class SVGLE_Settings(bpy.types.PropertyGroup):
    filepath: bpy.props.StringProperty(
        name="File", subtype="FILE_PATH", default="//camera_view.svg",
        description="Where the SVG is written. Keep the same path to sync into Illustrator")
    include_reference: bpy.props.BoolProperty(
        name="Include render", default=False,
        description="Render the frame and put it in the SVG as a hidden reference image")


class SVGLE_OT_export(bpy.types.Operator):
    bl_idname = "svgle.export"
    bl_label = "Export Camera View"
    bl_description = "Write what the active camera sees to a layered SVG"

    def execute(self, context):
        settings = context.scene.svg_light_export
        path = bpy.path.abspath(settings.filepath)
        if settings.filepath.startswith("//") and not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend file first, or choose a full file path")
            return {"CANCELLED"}
        start = time.time()
        try:
            warnings = exporter.export(context, path, settings.include_reference)
        except exporter.ExportError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for text in warnings:
            self.report({"WARNING"}, text)
        self.report({"INFO"}, "Exported %s in %.1fs" % (path, time.time() - start))
        return {"FINISHED"}


class SVGLE_PT_panel(bpy.types.Panel):
    bl_label = "SVG Export"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "SVG Export"

    def draw(self, context):
        settings = context.scene.svg_light_export
        self.layout.prop(settings, "filepath")
        self.layout.prop(settings, "include_reference")
        self.layout.operator(SVGLE_OT_export.bl_idname, icon="EXPORT")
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
