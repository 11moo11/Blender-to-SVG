"""Check the updater against a local stand-in for GitHub.

    python tests/test_updater.py      (needs bpy)
"""

import http.server
import io
import os
import shutil
import sys
import tempfile
import threading
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from blender_svg_export import updater  # noqa: E402

SOURCE = os.path.join(ROOT, updater.ADDON_FOLDER)


def repository_zip(changes=None, drop=()):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in os.listdir(SOURCE):
            path = os.path.join(SOURCE, name)
            if os.path.isfile(path) and name not in drop:
                with open(path, "rb") as handle:
                    content = (changes or {}).get(name, handle.read())
                archive.writestr("owner-repo-abc123/%s/%s" % (updater.ADDON_FOLDER, name), content)
        archive.write(os.path.join(ROOT, updater.SCRIPT_PATH), "owner-repo-abc123/" + updater.SCRIPT_PATH)
    return buffer.getvalue()


class GitHub(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        expected = "/repos/%s/zipball/%s" % (updater.REPOSITORY, updater.BRANCH)
        if self.headers["Authorization"] not in (None, "Bearer good"):
            self.send_error(401)
        elif self.path != expected:
            self.send_error(404)
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(repository_zip())

    def log_message(self, *args):
        pass


def fails(function, words):
    try:
        function()
    except updater.UpdateError as error:
        assert words in str(error), error
    else:
        raise AssertionError("expected an error mentioning " + words)


server = http.server.HTTPServer(("127.0.0.1", 0), GitHub)
threading.Thread(target=server.serve_forever, daemon=True).start()
updater.API = "http://127.0.0.1:%d" % server.server_port
os.environ["no_proxy"] = "127.0.0.1"

files, script = updater.read_release(updater.download("good", updater.BRANCH))
assert updater.REQUIRED <= set(files) and script
assert updater.download("", updater.BRANCH)  # a public repository needs no token
fails(lambda: updater.download("bad", updater.BRANCH), "token")
fails(lambda: updater.download("good", "no-such-branch"), "branch")
fails(lambda: updater.read_release(b"not a zip"), "damaged")
fails(lambda: updater.read_release(repository_zip(drop=("updater.py",))), "does not contain")
fails(lambda: updater.read_release(repository_zip({"exporter.py": b"def broken(:"})), "broken")

folder = os.path.join(tempfile.mkdtemp(), "installed")
shutil.copytree(SOURCE, folder, ignore=shutil.ignore_patterns("__pycache__"))
assert updater.changed_files(files, folder) == []
newer, _ = updater.read_release(repository_zip({"gradient.py": b"VALUE = 2\n"}))
assert updater.changed_files(newer, folder) == ["gradient.py"]
updater.install(newer, ["gradient.py"], folder)
assert open(os.path.join(folder, "gradient.py"), "rb").read() == b"VALUE = 2\n"
assert not [n for n in os.listdir(folder) if n.endswith(".new")]
server.shutdown()
print("updater: all checks passed")
sys.stdout.flush()
os._exit(0)
