"""Update this add-on from its GitHub repository."""

import io
import os
import threading
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import bpy

API = "https://api.github.com"
REPOSITORY = "11moo11/Blender-to-SVG"
BRANCH = "main"
ADDON_FOLDER = "blender_svg_export"
SCRIPT_PATH = "illustrator/Blender_Sync.jsx"
REQUIRED = {"__init__.py", "updater.py", "blender_manifest.toml"}
HERE = os.path.dirname(os.path.abspath(__file__))

# Set by the background check at startup.
update_available = False


class UpdateError(Exception):
    pass


def download(token, branch):
    """The repository at `branch`, as zip bytes."""
    url = "%s/repos/%s/zipball/%s" % (API, REPOSITORY, urllib.parse.quote(branch, safe="/"))
    headers = {"User-Agent": "svg-light-export", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise UpdateError("GitHub rejected the token. It may have expired") from None
        if error.code == 404:
            raise UpdateError("GitHub found nothing: check the branch name. A private repository "
                              "also needs a token") from None
        if error.code in (403, 429):
            raise UpdateError("GitHub is limiting requests; try again in an hour") from None
        raise UpdateError("GitHub answered with error %d" % error.code) from None
    except (urllib.error.URLError, OSError) as error:
        raise UpdateError("Could not reach GitHub: %s" % getattr(error, "reason", error)) from None


def read_release(data):
    """Pick the add-on files and the Illustrator script out of a repository zip."""
    files, script = {}, None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                parts = name.split("/")[1:]  # drop GitHub's top folder
                if len(parts) == 2 and parts[0] == ADDON_FOLDER:
                    if parts[1].endswith(".py") or parts[1] == "blender_manifest.toml":
                        files[parts[1]] = archive.read(name)
                elif "/".join(parts) == SCRIPT_PATH:
                    script = archive.read(name)
    except zipfile.BadZipFile:
        raise UpdateError("The download was damaged; try again") from None
    if not REQUIRED <= set(files):
        raise UpdateError("That branch does not contain the add-on")
    # Never install code that cannot even load.
    for name, content in files.items():
        if name.endswith(".py"):
            try:
                compile(content, name, "exec")
            except (SyntaxError, ValueError):
                raise UpdateError("The new %s is broken; nothing was changed" % name) from None
    return files, script


def differs(path, content):
    if not os.path.isfile(path):
        return True
    with open(path, "rb") as handle:
        return handle.read().replace(b"\r\n", b"\n") != content.replace(b"\r\n", b"\n")


def changed_files(files, folder=HERE):
    return [name for name, content in files.items() if differs(os.path.join(folder, name), content)]


def install(files, names, folder=HERE):
    """Write every new file beside the old one first, then swap them all in."""
    for name in names:
        with open(os.path.join(folder, name + ".new"), "wb") as handle:
            handle.write(files[name])
    for name in names:
        os.replace(os.path.join(folder, name + ".new"), os.path.join(folder, name))


def preferences():
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon else None


class SVGLE_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    token: bpy.props.StringProperty(
        name="GitHub token (optional)", subtype="PASSWORD",
        description="Leave empty: only needed if the repository is made private")
    branch: bpy.props.StringProperty(name="Branch", default=BRANCH)
    check_on_start: bpy.props.BoolProperty(
        name="Check for updates when Blender starts", default=True)

    def draw(self, context):
        self.layout.prop(self, "token")
        self.layout.prop(self, "branch")
        self.layout.prop(self, "check_on_start")
        self.layout.operator(SVGLE_OT_update.bl_idname, icon="FILE_REFRESH")


class SVGLE_OT_update(bpy.types.Operator):
    bl_idname = "svgle.update"
    bl_label = "Update from GitHub"
    bl_description = "Download the latest version of the add-on and the Illustrator script"

    def execute(self, context):
        global update_available
        if not bpy.app.online_access:
            self.report({"ERROR"}, "Turn on Preferences > System > Network > Allow Online Access")
            return {"CANCELLED"}
        prefs = preferences()
        if prefs is None:
            self.report({"ERROR"}, "Enable the add-on in Preferences first")
            return {"CANCELLED"}
        try:
            files, script = read_release(download(prefs.token.strip(), prefs.branch.strip()))
            names = changed_files(files)
            install(files, names)
            script_note = self.save_script(context, script)
        except UpdateError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        except OSError as error:
            self.report({"ERROR"}, "Could not save the update: %s" % error)
            return {"CANCELLED"}
        update_available = False
        if names:
            version = tomllib.loads(files["blender_manifest.toml"].decode("utf-8")).get("version", "?")
            self.report({"WARNING"}, "Updated to %s. Restart Blender to finish.%s" % (version, script_note))
        else:
            self.report({"INFO"}, "The add-on is already up to date.%s" % script_note)
        return {"FINISHED"}

    def save_script(self, context, script):
        """Keep the Illustrator script next to the exported SVG."""
        path = context.scene.svg_light_export.filepath
        if script is None or not path or (path.startswith("//") and not bpy.data.filepath):
            return ""
        target = os.path.join(os.path.dirname(bpy.path.abspath(path)), "Blender_Sync.jsx")
        if not differs(target, script):
            return ""
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(script)
        return " Illustrator script saved to %s" % target


def _check(token, branch):
    global update_available
    try:
        files, _ = read_release(download(token, branch))
        update_available = bool(changed_files(files))
    except (UpdateError, OSError):
        pass  # a silent check; the button reports problems


def _start_check():
    prefs = preferences()
    if prefs and prefs.check_on_start and bpy.app.online_access:
        threading.Thread(target=_check, args=(prefs.token.strip(), prefs.branch.strip()), daemon=True).start()
    return None


CLASSES = (SVGLE_OT_update, SVGLE_Preferences)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.timers.register(_start_check, first_interval=3.0, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_start_check):
        bpy.app.timers.unregister(_start_check)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
