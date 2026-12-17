"""One case for each content rule. Each case also runs through pack.py, which makes the zip in the release workflow of the library. The two have to agree,
except where a case says otherwise. tests/pack.py is an unchanged copy of .github/actions/pack-maven-repository/pack.py in framefork-gradle-plugins."""
import dataclasses
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support
import archive
import content
from refused import Refused
from support import ARTIFACT, JAR, MARKER_POM, MODULE, POM, VERSION

FOREIGN = f"org/framefork/oak/{VERSION}/oak-{VERSION}"


def change(**changes):
    """Changes released files before the checksums and signatures are made, so that nothing else is wrong. None removes a file."""
    def apply(files):
        return {path: data for path, data in (files | {PATHS[name]: data for name, data in changes.items()}).items() if data is not None}
    return apply


PATHS = {"jar": JAR, "pom": POM, "module": MODULE, "marker": MARKER_POM, "sources": JAR.replace(".jar", "-sources.jar"), "foreign": FOREIGN + ".pom",
         "other_version": f"{ARTIFACT}/0.3.0/acorn-0.3.0.pom", "other_name": f"{ARTIFACT}/{VERSION}/oak-{VERSION}.jar", "longer_version": f"{ARTIFACT}/{VERSION}/acorn-{VERSION}1.jar",
         "shallow": "acorn.jar"}


def pom(**parts):
    return support.pom(parts.get("group", "org.framefork"), parts.get("artifact", "acorn"), parts.get("version", VERSION), parts.get("more", ""))


WITHOUT_VERSION = pom().replace(f"<version>{VERSION}</version>".encode(), b"")
PARENT = f"<parent><groupId>org.framefork</groupId><artifactId>parent</artifactId><version>{VERSION}</version></parent>"
DOCTYPE = pom().replace(b"<project", b'<!DOCTYPE project [<!ENTITY e "x">]>\n<project')

# name: (change of the released files, message of the check here)
REFUSED_BY_BOTH = {
    "a version directory of another version": (change(other_version=pom(version="0.3.0")), "not in the directory of version 0.2.0"),
    "a file name of another artifact": (change(other_name=b"x"), "has to start with acorn-0.2.0"),
    "a file name of a version that only starts the same": (change(longer_version=b"x"), "has to start with acorn-0.2.0"),
    "a file that is not in a version directory": (change(shallow=b"x"), "may not publish there"),
    "no POM": (change(pom=None, module=None), "acorn-0.2.0.pom is missing"),
    "a POM with another group": (change(pom=pom(group="org.example")), "coordinates 'org.example:acorn:0.2.0'"),
    "a POM with another artifact": (change(pom=pom(artifact="oak")), "coordinates 'org.framefork:oak:0.2.0'"),
    "a POM with another version": (change(pom=pom(version="0.3.0")), "coordinates 'org.framefork:acorn:0.3.0'"),
    "a POM with a long text": (change(pom=pom(artifact="x" * 100_000)), r"x\.\.\. \(1000\d\d characters\), which do not fit"),
    "a POM that is not XML": (change(pom=b"x"), "not readable as XML"),
    "a POM in an unknown encoding": (change(pom=pom().replace(b"UTF-8", b"foo-bar")), "not readable as XML"),
    "a POM in an encoding that the parser cannot read": (change(pom=pom().replace(b"UTF-8", b"shift_jis")), "not readable as XML"),
    "an empty file": (change(sources=b""), "the file is empty"),
    "a POM with a DOCTYPE": (change(pom=DOCTYPE), "a POM with a DOCTYPE"),
    "a POM with a DOCTYPE in UTF-16": (change(pom=DOCTYPE.decode().replace("UTF-8", "UTF-16").encode("utf-16")), "a POM with a DOCTYPE"),
    "a POM with repositories": (change(pom=pom(more="<repositories/>")), "has <repositories>, which"),
    "a POM with plugin repositories": (change(pom=pom(more="<pluginRepositories/>")), "has <pluginRepositories>, which"),
    "a POM with repositories in a profile": (change(pom=pom(more="<profiles><profile><repositories/></profile></profiles>")), "has <repositories>, which"),
    "a POM with a relocation": (change(pom=pom(more="<distributionManagement><relocation/></distributionManagement>")), "has <relocation>, which"),
    "a POM with a second group": (change(pom=pom(more="<groupId>org.example</groupId>")), "more than one <groupId>"),
    "a POM with a second artifact": (change(pom=pom(more="<artifactId>oak</artifactId>")), "more than one <artifactId>"),
    "a POM with a second version": (change(pom=pom(more="<version>1</version>")), "more than one <version>"),
    "a POM with a second parent": (change(pom=WITHOUT_VERSION.replace(b"</project>", (PARENT + PARENT).encode() + b"</project>")), "more than one <parent>"),
    "a POM with another root element": (change(pom=pom().replace(b"<project", b"<html").replace(b"</project", b"</html")), "not a <project> with all elements"),
    "a POM without a namespace": (change(pom=pom().replace(b' xmlns="http://maven.apache.org/POM/4.0.0"', b"")), "not a <project> with all elements"),
    "a POM with an element of another namespace": (change(pom=pom(more='<x:groupId xmlns:x="u">org.example</x:groupId>')), "not a <project> with all elements"),
    "a POM that is too large": (change(pom=pom(more="<a/>" * 262_144)), "acorn-0.2.0.pom: the file has .* the limit for this kind is 1048576"),
    "a module file that is too large": (change(module=b'{"variants": []}' + b" " * 1_048_561), "acorn-0.2.0.module: the file has 1048577 bytes"),
    "no jar": (change(jar=None, module=None, pom=pom().replace(b"published-with-gradle-metadata", b"")), "acorn-0.2.0.jar is missing"),
    "no module file, although the POM announces it": (change(module=None), "acorn-0.2.0.module is missing"),
    "a jar that differs from the module file": (change(jar=b"another jar"), "names the file 'acorn-0.2.0.jar', which is missing or has another hash"),
    "no sources, although the module file names them": (change(sources=None), "names the file 'acorn-0.2.0-sources.jar'"),
    "a module file that is not JSON": (change(module=b"x"), "not readable as Gradle module metadata"),
    "a module file without variants": (change(module=b"{}"), "not readable as Gradle module metadata"),
    "a module file with another structure": (change(module=b'{"variants": ["x"]}'), "not readable as Gradle module metadata"),
    "a module file that is nested too deep": (change(module=b"[" * 200_000), "not readable as Gradle module metadata"),
}
# pack.py does not know libraries.toml.
REFUSED_ONLY_HERE = {
    "an artifact that is not in libraries.toml": (change(foreign=pom(artifact="oak", more="<packaging>pom</packaging>").replace(b"published-with-gradle-metadata", b"")), "acorn may not publish there"),
}
# Changes of the complete set of files. name: (change, message of the check here)
WRONG_COMPANIONS = {
    "no .md5": (lambda f: without(f, JAR + ".md5"), ".jar.md5 is missing or does not match"),
    "no .sha1": (lambda f: without(f, JAR + ".sha1"), ".jar.sha1 is missing or does not match"),
    "a wrong .md5": (lambda f: f | {JAR + ".md5": f[POM + ".md5"]}, ".jar.md5 is missing or does not match"),
    "a wrong .sha1": (lambda f: f | {JAR + ".sha1": f[POM + ".sha1"]}, ".jar.sha1 is missing or does not match"),
    "a .sha1 with a line break": (lambda f: f | {JAR + ".sha1": f[JAR + ".sha1"] + b"\n"}, ".jar.sha1 is missing or does not match"),
    "no .asc": (lambda f: without(f, JAR + ".asc"), "the signature .*.jar.asc is missing"),
    "a checksum without its file": (lambda f: without(f, MARKER_POM, MARKER_POM + ".asc"), "does not belong into a release"),
    "a signature without its file": (lambda f: f | {JAR.replace(".jar", "-x.jar.asc"): f[JAR + ".asc"]}, "does not belong into a release"),
    "a checksum of a signature": (lambda f: f | {JAR + ".asc.md5": b"x"}, "does not belong into a release"),
    "another kind of file": (lambda f: f | {f"{ARTIFACT}/{VERSION}/install.sh": b"x"}, "does not belong into a release"),
}
# pack.py leaves these out, so they never get into a zip that it made.
LEFT_OUT_BY_PACK = {name: lambda f, name=name: f | {f"{ARTIFACT}/{name}": b"x"} for name in (
    f"{VERSION}/acorn-{VERSION}.jar.sha256", f"{VERSION}/acorn-{VERSION}.jar.sha512", "maven-metadata.xml", "maven-metadata.xml.sha1")}


def without(files, *paths):
    return {path: data for path, data in files.items() if path not in paths}


def complete(files):
    return support.with_invented_signatures(support.with_checksums(files))


def pack(files):
    """The zip that pack.py makes of these files, or None if it refuses them."""
    with tempfile.TemporaryDirectory() as directory:
        staged, output = Path(directory) / "staged", Path(directory) / "maven-repository.zip"
        for path, data in files.items():
            (staged / path).parent.mkdir(parents=True, exist_ok=True)
            (staged / path).write_bytes(data)
        result = subprocess.run([sys.executable, "-I", support.ROOT / "tests/pack.py", staged, VERSION, output, "true"], capture_output=True, text=True)
        if result.returncode and not result.stderr.startswith("::error::"):
            raise AssertionError(f"pack.py failed instead of refusing: {result.stderr}")
        return None if result.returncode else output.read_bytes()


class ContentTest(unittest.TestCase):
    def refuses(self, files, message):
        with self.assertRaisesRegex(Refused, message):
            content.check(files, support.library(), VERSION)

    def test_accepts_what_pack_makes(self):
        files = complete(support.released_files())
        packed = archive.read(pack(files))
        self.assertEqual(packed, files)
        content.check(packed, support.library(), VERSION)

    def test_accepts_coordinates_from_the_parent(self):
        files = complete(change(pom=WITHOUT_VERSION.replace(b"  <groupId>org.framefork</groupId>", PARENT.encode()))(support.released_files()))
        content.check(archive.read(pack(files)), support.library(), VERSION)

    def test_refused_by_both(self):
        for name, (changed, message) in REFUSED_BY_BOTH.items():
            with self.subTest(name):
                files = complete(changed(support.released_files()))
                self.refuses(files, message)
                self.assertIsNone(pack(files))
        for name, (changed, message) in WRONG_COMPANIONS.items():
            with self.subTest(name):
                files = changed(complete(support.released_files()))
                self.refuses(files, message)
                self.assertIsNone(pack(files))

    def test_refused_only_here(self):
        for name, (changed, message) in REFUSED_ONLY_HERE.items():
            with self.subTest(name):
                files = complete(changed(support.released_files()))
                self.refuses(files, message)
                self.assertIsNotNone(pack(files))

    def test_directories_that_only_start_like_an_own_one(self):
        library = dataclasses.replace(support.library(), artifacts=[ARTIFACT])
        for group, artifact in [("org.framefork", "acorn2"), ("org.framefork", "Acorn"), ("org.framefork.acorn", "plugin"), (f"org.framefork.acorn.{VERSION}", "x"), ("org", "framefork")]:
            with self.subTest(f"{group}:{artifact}"):
                path = f"{group.replace('.0.2.0', '/0.2.0').replace('org.framefork', 'org/framefork').replace('framefork.acorn', 'framefork/acorn')}/{artifact}/{VERSION}/{artifact}-{VERSION}.pom"
                with self.assertRaisesRegex(Refused, "acorn may not publish there"):
                    content.check(complete({path: pom(group=group, artifact=artifact, more="<packaging>pom</packaging>")}), library, VERSION)

    def test_a_file_is_hashed_once(self):
        """A module file can name the same jar many thousand times."""
        files = support.released_files()
        entry = {"url": JAR.rpartition("/")[2], "sha256": hashlib.sha256(files[JAR]).hexdigest()}
        files = complete(files | {MODULE: json.dumps({"variants": [{"files": [entry] * 5000}]}).encode()})
        with mock.patch.object(content.hashlib, "sha256", wraps=hashlib.sha256) as sha256:
            content.check(files, support.library(), VERSION)
        self.assertEqual(sha256.call_count, 1)

    def test_left_out_by_pack(self):
        files = complete(support.released_files())
        for name, changed in LEFT_OUT_BY_PACK.items():
            with self.subTest(name):
                self.refuses(changed(files), "does not belong into a release")
                self.assertEqual(archive.read(pack(changed(files))), files)

    def test_large_signature(self):
        self.refuses(complete(support.released_files()) | {JAR + ".asc": b"x" * 65_537}, ".jar.asc: the file has 65537 bytes, the limit for this kind is 65536")

    def test_empty_zip(self):
        self.refuses({}, "the zip has no files")


if __name__ == "__main__":
    unittest.main()
