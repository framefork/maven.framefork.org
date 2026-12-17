"""Does what the start page says, with a real Gradle and a real Maven, against a Maven repository on this machine. Not part of the normal tests, because the builds
need the internet. Needs a JDK 21, curl and GnuPG:

    python3 tests/howto_build.py [--gradle COMMAND]... [--maven COMMAND]... ZIP...

ZIP: maven-repository.zip of one or more releases of the Gradle plugins. Gradle gets the newest of them. The plugins need Gradle 9, so an older Gradle gets only a library.

Every snippet is cut out of the generated page. Only the address is replaced. The library is an invented one, so it can come only from this machine."""
import argparse
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
import zipfile
from io import BytesIO
from pathlib import Path

import support
import pages
import gradle_build
from gradle_check import LIBRARY, PUBLIC

PLUGINS = "org/framefork/build/"
CENTRAL = ("org.slf4j", "slf4j-api", "2.0.17")  # has a parent POM and a BOM, so there is something that could be asked for in the wrong place
ACORN = "/org/framefork/acorn/"


def acorn():
    """A jar with one file, and a POM."""
    jar = BytesIO()
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr(support.entry("acorn.txt"), "An acorn.\n")
    dependency = "<modelVersion>4.0.0</modelVersion><dependencies><dependency><groupId>%s</groupId><artifactId>%s</artifactId><version>%s</version></dependency></dependencies>" % CENTRAL
    pom = support.pom("org.framefork", "acorn", support.VERSION, dependency).replace(b"published-with-gradle-metadata", b"")
    return support.with_checksums({support.JAR: jar.getvalue(), support.POM: pom})


def snippets(page):
    return {element.get("id"): element.text for element in ElementTree.fromstring(page).iter("code") if element.get("id")}


def run(command, directory, files, environment=None):
    """(exit code, output) of the command in a new project with these files."""
    for path, content in files.items():
        (directory / path).parent.mkdir(parents=True, exist_ok=True)
        (directory / path).write_text(content, encoding="utf-8")
    result = subprocess.run(command, cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=os.environ | (environment or {}))
    return result.returncode, result.stdout


def check(what, result, requests, works=True, says=(), only=()):
    """only: the paths that the server may be asked for, and at least one of each has to be found there."""
    code, output = result
    asked = [request.split(" ", 1) for request in requests]
    problems = [] if (code == 0) == works else [f"the exit code is {code}"]
    problems += [f"the output does not say {text!r}" for text in says if text not in output]
    problems += [f"asked for {path}" for _, path in asked if only and not path.startswith(tuple(only))]
    problems += [f"got nothing from {path}" for path in only if not any(status == "200" and asked_path.startswith(path) for status, asked_path in asked)]
    if problems:
        print(output, *requests, sep="\n")
        raise SystemExit(f"FAILED: {what}: {'; '.join(problems)}")
    print(f"ok: {what}, {len(asked)} requests", *(f"    {line.strip()}" for line in output.splitlines() if any(text in line for text in says)), sep="\n", flush=True)


def gradle_library(gradle, page, address, home):
    """The second block: a project gets a library from here and another one from Maven Central."""
    with tempfile.TemporaryDirectory() as project:
        return run([gradle, "--gradle-user-home", home, "--no-daemon", "--console=plain", "--quiet", "files"], Path(project), {
            "settings.gradle.kts": gradle_build.with_address(page["gradle"], address),
            "build.gradle.kts": f'plugins {{ `java-library` }}\ndependencies {{ implementation("org.framefork:acorn:{support.VERSION}") }}\n'
                                'val jars: FileCollection = configurations.runtimeClasspath.get()\ntasks.register("files") { doLast { jars.forEach { println(it.name) } } }\n'})


def gradle_plugin(gradle, page, address, home, version, signatures):
    """The first block, with the version that the page of the plugins has. signatures: what the snippet for the key check does in the project before."""
    with tempfile.TemporaryDirectory() as name:
        project = Path(name)
        if signatures:
            code, output = run(["bash", "-euc", page[f"signatures-{LIBRARY}"]], project, {})
            fingerprint = re.search("(?:[0-9A-F]{4} ){9}[0-9A-F]{4}", page["html"].decode())[0]
            assert code == 0 and fingerprint.replace(" ", "") in output.replace(" ", ""), f"the key does not have the fingerprint {fingerprint}:\n{output}"
        return run([gradle, "--gradle-user-home", home, "--no-daemon", "--console=plain", "help"], project, {
            "settings.gradle.kts": gradle_build.with_address(page["gradle"], address) + f'\n\nplugins {{\n    id("org.framefork.build") version "{version}"\n}}\n',
            "gradle.properties": "org.gradle.dependency.verification.console=verbose\n"})


def maven(command, page, address, home, with_filter):
    with tempfile.TemporaryDirectory() as project:
        pom = support.pom("org.example", "oak", "1", "<modelVersion>4.0.0</modelVersion>\n" + page["maven-pom"].replace(PUBLIC, address) + f"""
  <dependencies><dependency><groupId>org.framefork</groupId><artifactId>acorn</artifactId><version>{support.VERSION}</version></dependency></dependencies>""").decode()
        assert address in pom, "the page does not name the public address"
        files = {"pom.xml": pom.replace("published-with-gradle-metadata", ""), "src/main/resources/oak.txt": "An oak.\n"}
        if with_filter:
            texts = [element.text for element in ElementTree.fromstring(page["html"]).iter("code")]
            for path, snippet in ((".mvn/maven.config", "maven-config"), (".mvn/rrf/groupId-framefork.txt", "maven-groups")):
                assert path in texts, f"the page does not name {path}"
                files[path] = page[snippet] + "\n"
        # test-compile needs the jars, and the project has nothing to compile
        return run([command, "--batch-mode", f"-Dmaven.repo.local={home}", "test-compile"], Path(project), files)


def major(gradle):
    output = subprocess.run([gradle, "--version"], capture_output=True, text=True, check=True).stdout
    return int(next(line for line in output.splitlines() if line.startswith("Gradle ")).split()[1].split(".")[0])


def main(gradles, mavens, zips):
    with tempfile.TemporaryDirectory() as name:
        scratch = Path(name)
        good = scratch / "good"
        gradle_build.tree(zips, good)
        gradle_build.write(acorn(), good)
        html = (good / "index.html").read_bytes()
        page = snippets(html) | {"html": html}
        version = max((path.name for path in (good / PLUGINS / "framefork-gradle-plugins").iterdir() if path.is_dir()), key=pages.version_key)
        number = iter(range(1000))

        def home():
            return scratch / f"home-{next(number)}"

        for command in mavens:
            with gradle_build.server(good) as (address, requests):
                check(f"{command}: Maven with all three snippets", maven(command, page, address, home(), True), requests, says=["BUILD SUCCESS"], only=[ACORN])
            with gradle_build.server(good) as (address, requests):
                check(f"{command}: Maven with only the repository", maven(command, page, address, home(), False), requests, says=["BUILD SUCCESS"])
                assert any("/org/slf4j/" in request for request in requests), "Maven does not need the filter, so the page is not right"
        if not gradles:
            return

        plugin_files = {path.relative_to(good).as_posix(): path.read_bytes() for path in (good / PLUGINS).rglob("*") if path.is_file() and path.parent.name == version}
        released = {path: content for path, content in plugin_files.items() if not path.endswith((".asc", ".md5", ".sha1"))}
        key = support.Key(scratch, "foreign")
        try:
            foreign = support.with_checksums(key.sign(released))
        finally:
            key.stop_agent()
        changed = {path: content + b"\0" for path, content in released.items() if path.endswith(f"framefork-gradle-plugins-{version}.jar")}
        assert len(changed) == 1
        bad = {"signed with another key": (foreign, ["but it wasn't found in any key server"]), "with a changed jar": (support.with_checksums(changed), ["but signature didn't match"])}

        for command in gradles:
            with gradle_build.server(good) as (address, requests):
                check(f"{command}: a library", gradle_library(command, page, address, home()), requests, says=[f"acorn-{support.VERSION}.jar", f"{CENTRAL[1]}-{CENTRAL[2]}.jar"], only=[ACORN])
            if major(command) < 9:
                print(f"skipped: {command}: the plugins need Gradle 9")
                continue
            for signatures in (False, True):
                with gradle_build.server(good) as (address, requests):
                    check(f"{command}: the plugin {version}{', with the key check' if signatures else ''}", gradle_plugin(command, page, address, home(), version, signatures), requests,
                          says=["BUILD SUCCESSFUL"], only=[f"/{PLUGINS}"])
            for what, (files, says) in bad.items():
                directory = scratch / f"{next(number)}"
                gradle_build.write(plugin_files | files, directory)
                with gradle_build.server(directory) as (address, requests):
                    check(f"{command}: refuses the plugin {what}", gradle_plugin(command, page, address, home(), version, True), requests, works=False,
                          says=["Dependency verification failed", *says], only=[f"/{PLUGINS}"])
                with gradle_build.server(directory) as (address, requests):
                    check(f"{command}: takes the plugin {what} without the key check", gradle_plugin(command, page, address, home(), version, False), requests, says=["BUILD SUCCESSFUL"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gradle", metavar="COMMAND", action="append", default=[])
    parser.add_argument("--maven", metavar="COMMAND", action="append", default=[])
    parser.add_argument("zips", metavar="ZIP", nargs="+")
    options = parser.parse_args()
    main(options.gradle, options.maven, options.zips)
