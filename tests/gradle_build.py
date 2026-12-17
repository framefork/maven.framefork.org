"""Lets a real Gradle build a project with the block from the page of the plugins, against a Maven repository on this machine. Not part of the normal tests,
because Gradle downloads the other plugins from the internet. Needs a JDK 21 or newer:

    python3 tests/gradle_build.py [--key-check DIRECTORY] GRADLE ZIP...

GRADLE: the command of Gradle 9. ZIP: maven-repository.zip of one or more releases. The page recommends the newest of them, so that is what Gradle gets.
DIRECTORY: docs/consumer of framefork-gradle-plugins. Then Gradle accepts only plugins that are signed with framefork's key."""
import argparse
import functools
import http.server
import tempfile
import threading
from pathlib import Path

import support
import archive
import configuration
import gradle_check
import pages
from gradle_check import KEY_CHECK, LIBRARY, PUBLIC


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


def main(gradle, zips, key_check):
    requests = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            requests.append(f"{int(code)} {self.path}")

        def log_error(self, *_):
            pass

    with tempfile.TemporaryDirectory() as directory:
        tree(zips, Path(directory))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=directory))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        settings = gradle_check.block((Path(directory) / LIBRARY / "index.html").read_bytes())
        local = settings.replace(f'url = uri("{PUBLIC}")', f'url = uri("http://127.0.0.1:{server.server_port}")\n            isAllowInsecureProtocol = true')
        assert local != settings, "the page does not name the public address"
        try:
            gradle_check.build(gradle, local, {name: (key_check / name).read_bytes() for name in KEY_CHECK} if key_check else {})
        finally:
            server.shutdown()
            print(*requests, sep="\n")
    print("the build with the block from the page works")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--key-check", metavar="DIRECTORY", type=Path)
    parser.add_argument("gradle", metavar="GRADLE")
    parser.add_argument("zips", metavar="ZIP", nargs="+")
    options = parser.parse_args()
    main(options.gradle, options.zips, options.key_check)
