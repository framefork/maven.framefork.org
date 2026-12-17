"""The rules for the files of one release. A published version cannot be corrected, so everything that would make it unusable is refused as well."""
import hashlib
import json

import pom
from refused import Refused, quoted

CHECKSUMS = {".md5": hashlib.md5, ".sha1": hashlib.sha1}
# Reading XML or JSON takes many times its size in memory. The largest POM or module file of framefork has 7 KB, a signature less than 1 KB.
MAX_BYTES = {".pom": 1024 * 1024, ".module": 1024 * 1024, ".asc": 64 * 1024}


def check(files, library, version):
    """files: {path: content} of the whole zip."""
    for path, content in files.items():
        if len(content) > (limit := MAX_BYTES.get("." + path.rpartition(".")[2], len(content))):
            raise Refused(f"{path}: the file has {len(content)} bytes, the limit for this kind is {limit}")
    released = [path for path in files if path.endswith((".jar", ".pom", ".module"))]
    for path in released:
        check_path(path, library, version)
        check_companions(path, files)
    belonging = {path + suffix for path in released for suffix in ("", ".asc", *CHECKSUMS)}
    for path in sorted(files.keys() - belonging):
        raise Refused(f"{path}: does not belong into a release. Allowed are .jar, .pom and .module files, each with its .asc, .md5 and .sha1")
    if not released:
        raise Refused("the zip has no files")
    for directory in sorted({path.rpartition("/")[0] for path in released}):
        check_version_directory(directory, files)


def check_path(path, library, version):
    directory, _, file_name = path.rpartition("/")
    artifact_directory, _, version_directory = directory.rpartition("/")
    if artifact_directory not in library.artifacts:
        raise Refused(f"{path}: {library.name} may not publish there. A new artifact needs lock rules and an entry in libraries.toml")
    if version_directory != version:
        raise Refused(f"{path}: not in the directory of version {version}")
    artifact = artifact_directory.rpartition("/")[2]
    if not file_name.startswith((f"{artifact}-{version}.", f"{artifact}-{version}-")):
        raise Refused(f"{path}: the file name has to start with {artifact}-{version}")


def check_companions(path, files):
    if not files[path]:
        raise Refused(f"{path}: the file is empty")
    if path + ".asc" not in files:
        raise Refused(f"{path}: the signature {path}.asc is missing")
    for suffix, algorithm in CHECKSUMS.items():
        if files.get(path + suffix) != algorithm(files[path]).hexdigest().encode():
            raise Refused(f"{path}: {path}{suffix} is missing or does not match")


def check_version_directory(directory, files):
    group, artifact, version = directory.rsplit("/", 2)
    base = f"{directory}/{artifact}-{version}"
    if base + ".pom" not in files:
        raise Refused(f"{directory}: {artifact}-{version}.pom is missing")
    for path in sorted(path for path in files if path.startswith(directory + "/") and path.endswith(".pom")):
        try:
            project = pom.parse(files[path])
        except Refused as e:
            raise Refused(f"{path}: {e}")
        if project.coordinates != f"{group.replace('/', '.')}:{artifact}:{version}":
            raise Refused(f"{path}: the POM has the coordinates {quoted(project.coordinates)}, which do not fit its path")
        if project.packaging == "jar" and base + ".jar" not in files:
            raise Refused(f"{directory}: {artifact}-{version}.jar is missing")
    # Gradle writes this comment into the POM, and then expects the .module file.
    if b"published-with-gradle-metadata" in files[base + ".pom"] and base + ".module" not in files:
        raise Refused(f"{directory}: {artifact}-{version}.module is missing, although the POM announces it")
    if base + ".module" in files:
        check_module(base + ".module", files)


def check_module(path, files):
    """Gradle refuses a file that differs from the hash in the .module file, so such a version could never be used."""
    directory = path.rpartition("/")[0]
    try:
        expected = [(file["url"], file["sha256"]) for variant in json.loads(files[path])["variants"] for file in variant.get("files", [])]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise Refused(f"{path}: not readable as Gradle module metadata ({type(e).__name__})")
    hashes = {}  # each file once, because the module file can name it many thousand times
    for url, sha256 in expected:
        named = f"{directory}/{url}"
        if named in files and named not in hashes:
            hashes[named] = hashlib.sha256(files[named]).hexdigest()
        if hashes.get(named, "missing") != sha256:
            raise Refused(f"{path}: it names the file {quoted(url)}, which is missing or has another hash")
