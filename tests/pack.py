"""pack.py DIRECTORY VERSION OUTPUT SIGNED: one zip with one version of a staged Maven repository. SIGNED is true or false.

Entries are sorted, dated 1980 and stored without compression, so the hash of the zip depends only on the names and contents of the files.
A GitHub release cannot be changed, so a zip that framefork/maven.framefork.org would refuse must never get into one. Therefore the rules for versions,
names, sizes, POMs and module files are the same as in its tools/. Only what depends on its libraries.toml is not known here.
Does not verify the signatures, only that they are there: sign-maven-repository verifies each one when it makes it."""
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ElementTree
import zipfile
from pathlib import Path

REAL = (".jar", ".pom", ".module")
CHECKSUMS = {".md5": hashlib.md5, ".sha1": hashlib.sha1}
NUMBER = "(?:0|[1-9][0-9]*)"  # Maven takes 0.08 and 0.8 for the same version
VERSION = re.compile(rf"{NUMBER}(?:\.{NUMBER}){{1,3}}(?:-(?:alpha|beta|milestone|rc)-?{NUMBER})?")
PATH = re.compile(r"(?=.{1,400}$)[A-Za-z0-9][A-Za-z0-9._+-]*(?:/[A-Za-z0-9][A-Za-z0-9._+-]*)*")
ARTIFACT_DIRECTORY = re.compile(r"[a-z][A-Za-z0-9._-]*(?:/[A-Za-z](?:[A-Za-z0-9._-]*[A-Za-z0-9])?){2,}")
MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_FILES = 1023  # GitHub attests at most 1,024 files at once: these and the zip itself
MAX_METADATA_BYTES = 1024 * 1024  # of a POM or a module file
MAVEN = "{http://maven.apache.org/POM/4.0.0}"
LEFT_OUT = re.compile(r".+\.(sha256|sha512)|maven-metadata\.xml(\.(md5|sha1|sha256|sha512))?")


def fail(message):
    sys.exit(f"::error::{message}")


class WithoutDoctype(ElementTree.TreeBuilder):
    """A DOCTYPE can declare entities, and a POM needs none. The parser calls this for every encoding, unlike a search in the bytes."""

    def doctype(self, name, public_id, system):
        fail("a POM has a DOCTYPE")


def read_pom(name, content):
    """The coordinates and the packaging. Refuses a POM that two programs could read in two ways, or that would send the users elsewhere."""
    try:
        project = ElementTree.fromstring(content, ElementTree.XMLParser(target=WithoutDoctype()))
    except (ElementTree.ParseError, LookupError, ValueError):  # the last two: an encoding that Python does not know, or that its parser does not support
        fail(f"{name}: not readable as XML")
    if project.tag != f"{MAVEN}project" or not all(element.tag.startswith(MAVEN) for element in project.iter()):
        fail(f"{name}: not a <project> with all elements in the namespace of Maven")
    for tag in ("repositories", "pluginRepositories", "relocation"):
        if project.find(f".//{MAVEN}{tag}") is not None:
            fail(f"{name}: has <{tag}>, which would send the users of the library to another server or artifact")

    def text(*path):
        element = project
        for tag in path:
            found = element.findall(MAVEN + tag)
            if len(found) > 1:
                fail(f"{name}: has more than one <{tag}> in the same place")
            if not found:
                return ""
            element = found[0]
        return (element.text or "").strip()

    # Maven takes a missing groupId or version from the parent.
    coordinates = ":".join([text("groupId") or text("parent", "groupId"), text("artifactId"), text("version") or text("parent", "version")])
    return coordinates, text("packaging") or "jar"


def check_module(name, files):
    """Gradle refuses a file that differs from the hash in the module file, so such a version could never be used."""
    try:
        named = {(file["url"], file["sha256"]) for variant in json.loads(files[name].read_bytes())["variants"] for file in variant.get("files", [])}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        fail(f"{name}: not readable as Gradle module metadata")
    for url, sha256 in named:
        path = files.get(f"{name.rpartition('/')[0]}/{url}")
        if path is None or hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
            fail(f"{name}: names the file {url!r}, which is missing or has another hash")


def main(directory, version, output, signed):
    output.unlink(missing_ok=True)  # after a failure there must be no zip, not even an old one
    if signed not in ("true", "false"):
        fail("signed has to be true or false")
    if not VERSION.fullmatch(version):
        fail(f"the version {version!r} could not be published. Allowed are 1.2, 1.2.3 and 1.2.3.4, optionally with -alpha-1, -beta-1, -milestone-1 or -rc-1 at the end")
    if not directory.is_dir():
        fail("the directory to pack does not exist")
    files = {}
    for path in sorted(directory.rglob("*")):
        # repr, because a name with a line break could start a workflow command in the log
        name = path.relative_to(directory).as_posix()
        if path.is_symlink() or not PATH.fullmatch(name):
            fail(f"{name!r}: a link, unexpected characters or more than 400 of them")
        if not path.is_dir() and not path.is_file():
            fail(f"{name}: neither a regular file nor a directory")
        if path.is_file() and not LEFT_OUT.fullmatch(path.name):
            files[name] = path

    wanted = []
    for name, path in files.items():
        if path.suffix not in REAL:
            continue
        *group, artifact, version_directory, file_name = name.split("/") if name.count("/") > 2 else [""] * 4
        if version_directory != version or not re.match(re.escape(f"{artifact}-{version}") + "[.-]", file_name):
            fail(f"{name}: not a file of version {version!r} in the Maven layout")
        if not ARTIFACT_DIRECTORY.fullmatch("/".join([*group, artifact])):
            fail(f"{name}: the group needs at least two parts, and no part may start with a digit")
        base = "/".join([*group, artifact, version, f"{artifact}-{version}"])
        if f"{base}.pom" not in files:
            fail(f"{name}: there is no {artifact}-{version}.pom next to it")
        content = path.read_bytes()
        if not content:
            fail(f"{name}: is empty")
        if path.suffix != ".jar" and len(content) > MAX_METADATA_BYTES:
            fail(f"{name}: has {len(content)} bytes, the limit is {MAX_METADATA_BYTES}")
        if path.suffix == ".pom":
            found, packaging = read_pom(name, content)
            if found != f"{'.'.join(group)}:{artifact}:{version}":
                fail(f"{name}: does not fit the coordinates in the POM, {found[:200]!r}")
            if packaging == "jar" and f"{base}.jar" not in files:
                fail(f"{name}: there is no {artifact}-{version}.jar next to it")
            # Gradle writes this comment into the POM, and then expects the module file.
            if name == f"{base}.pom" and b"published-with-gradle-metadata" in content and f"{base}.module" not in files:
                fail(f"{name}: there is no {artifact}-{version}.module next to it, although the POM announces it")
        if name == f"{base}.module":
            check_module(name, files)
        for suffix, algorithm in CHECKSUMS.items():
            if name + suffix not in files:
                fail(f"{name}{suffix} is missing")
            if files[name + suffix].read_bytes() != algorithm(content).hexdigest().encode():
                fail(f"{name}{suffix} does not match its file")
        if signed == "true" and not (name + ".asc" in files and files[name + ".asc"].read_bytes().startswith(b"-----BEGIN PGP SIGNATURE-----")):
            fail(f"{name}.asc is missing or not a signature")
        wanted += [name, *(name + suffix for suffix in CHECKSUMS), *([name + ".asc"] if signed == "true" else [])]

    if other := sorted(files.keys() - set(wanted)):
        fail(f"{other[0]}: does not belong into the zip")
    if not any(name.endswith(".pom") for name in wanted):
        fail(f"there is no POM of version {version!r}")
    if len(wanted) > MAX_FILES:
        fail(f"the zip would have {len(wanted)} files, the limit is {MAX_FILES}")

    unfinished = output.with_name(output.name + ".part")
    unfinished.unlink(missing_ok=True)  # writing would follow a link
    with zipfile.ZipFile(unfinished, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(wanted):
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system, entry.external_attr = 3, 0o100644 << 16
            archive.writestr(entry, files[name].read_bytes())
    if unfinished.stat().st_size > MAX_ZIP_BYTES:
        fail(f"the zip would have {unfinished.stat().st_size} bytes, the limit is {MAX_ZIP_BYTES}")
    unfinished.replace(output)
    print(f"{output}: {len(wanted)} files, {output.stat().st_size} bytes, sha256 {hashlib.sha256(output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), sys.argv[4])
