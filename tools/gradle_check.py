"""Does what the page of the plugins says, with a real Gradle and an empty cache: gradle_check.py GRADLE. Needs a JDK 21 or newer.

It takes the block out of the public page, and the two files for the key check from the branch of framefork-gradle-plugins that the page links to. So a build
works only if the files, the page and the signatures fit together, and if the plugins that Gradle gets are signed with framefork's key."""
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import configuration
import records
import web
from refused import Refused
from verify import PUBLIC

LIBRARY = "framefork-gradle-plugins"
KEY_CHECK = ("verification-metadata.xml", "verification-keyring.keys")
FILES = "https://raw.githubusercontent.com"
MAX_BYTES = 1024 * 1024


def block(page):
    """The pages are written so that they are XML too."""
    return ElementTree.fromstring(page).find(".//code[@id='setup']").text


def build(gradle, settings, key_check):
    """Compiles a class in a project with these settings. key_check: {name: content} for the directory gradle."""
    with tempfile.TemporaryDirectory() as name:
        project = Path(name) / "project"
        for path, content in {
            "settings.gradle.kts": settings.encode(),
            "gradle.properties": b"org.gradle.dependency.verification.console=verbose\n",
            "modules/acorn/build.gradle.kts": b'plugins { id("org.framefork.build.library-published") }\n',
            "modules/acorn/src/main/java/org/example/Acorn.java": b"package org.example;\n\n/** An acorn. */\n@org.jspecify.annotations.NullMarked\npublic final class Acorn {\n}\n",
            **{f"gradle/{name}": content for name, content in key_check.items()},
        }.items():
            (project / path).parent.mkdir(parents=True, exist_ok=True)
            (project / path).write_bytes(content)
        result = subprocess.run([gradle, "--gradle-user-home", Path(name) / "home", "--project-dir", project, "--no-daemon", "--console=plain", ":acorn:compileJava"])
        if result.returncode or not (project / "modules/acorn/build/classes/java/main/org/example/Acorn.class").is_file():
            raise Refused("the build failed")


def download(url):
    content = web.get(url, MAX_BYTES)
    if content is None:
        raise Refused(f"{url} does not exist")
    return content


def main(gradle, root="."):
    settings = configuration.load(root)
    if not any(record["library"] == LIBRARY for record in records.load_all(root, settings)):
        print("The plugins are not published yet, so there is nothing to build with")
        return
    library = settings.library(LIBRARY)
    key_check = {name: download(f"{FILES}/{library.repository}/refs/heads/{library.default_branch}/docs/consumer/{name}") for name in KEY_CHECK}
    text = block(download(f"{PUBLIC}/{LIBRARY}/"))
    print(text, flush=True)
    build(gradle, text, key_check)
    print("A build with the block from the page works, and accepts only plugins with framefork's key")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Refused as e:
        sys.exit(f"::error::{e}")
