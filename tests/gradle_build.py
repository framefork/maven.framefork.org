"""Lets a real Gradle build a project with the block from the page of the plugins, against a Maven repository on this machine. Not part of the normal tests,
because Gradle downloads the other plugins from the internet. Needs a JDK 21 or newer:

    python3 tests/gradle_build.py GRADLE ZIP...

GRADLE: the command of Gradle 9. ZIP: maven-repository.zip of one or more releases. The page recommends the newest of them, so that is what Gradle gets."""
import functools
import http.server
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import support
import archive
import configuration
import pages

PUBLIC = "https://maven.framefork.org"
LIBRARY = "gradle-plugins"


def tree(zips, directory):
    """Writes what the Maven repository has after these releases."""
    known = []
    for path in zips:
        files = archive.read(Path(path).read_bytes())
        version = next(iter(files)).split("/")[-2]
        known.append({"library": LIBRARY, "version": version, "tag": f"v{version}", "published_at": "2026-12-20T10:11:12Z", "files": files})
        write(files, directory)
    write(pages.build(configuration.load(support.ROOT), known), directory)


def write(files, directory):
    for path, content in files.items():
        (directory / path).parent.mkdir(parents=True, exist_ok=True)
        (directory / path).write_bytes(content)


def block(directory):
    page = ElementTree.fromstring((directory / LIBRARY / "index.html").read_bytes())
    return page.find(".//code[@id='setup']").text


def main(gradle, *zips):
    requests = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            requests.append(f"{int(code)} {self.path}")

        def log_error(self, *_):
            pass

    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        tree(zips, root / "repository")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=root / "repository"))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        settings = block(root / "repository")
        local = settings.replace(f'url = uri("{PUBLIC}")', f'url = uri("http://127.0.0.1:{server.server_port}")\n            isAllowInsecureProtocol = true')
        assert local != settings, "the page does not name the public address"
        write({
            "settings.gradle.kts": local.encode(),
            "modules/acorn/build.gradle.kts": b'plugins { id("org.framefork.build.library-published") }\n',
            "modules/acorn/src/main/java/org/example/Acorn.java": b"package org.example;\n\n/** An acorn. */\n@org.jspecify.annotations.NullMarked\npublic final class Acorn {\n}\n",
        }, root / "project")
        result = subprocess.run([gradle, "--gradle-user-home", root / "home", "--project-dir", root / "project", "--no-daemon", "--console=plain", ":acorn:compileJava"])
        server.shutdown()
        print(*requests, sep="\n")
        assert (root / "project/modules/acorn/build/classes/java/main/org/example/Acorn.class").is_file() and not result.returncode, "the build failed"
        print("the build with the block from the page works")


if __name__ == "__main__":
    main(*sys.argv[1:])
