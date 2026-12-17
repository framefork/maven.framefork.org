"""A small invented library for the tests: one artifact with a jar, and a Gradle plugin marker, which has only a POM. The keys are made for each run."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.dont_write_bytecode = True

from configuration import Configuration, Library  # noqa: E402

SIGNER = "framefork/acorn/.github/workflows/release.yml"
VERSION, OLD_VERSION = "0.2.0", "0.1.0"
ARTIFACT, MARKER = "org/framefork/acorn", "org/framefork/acorn/org.framefork.acorn.gradle.plugin"
JAR = f"{ARTIFACT}/{VERSION}/acorn-{VERSION}.jar"
POM = JAR.replace(".jar", ".pom")
MODULE = JAR.replace(".jar", ".module")
MARKER_POM = f"{MARKER}/{VERSION}/org.framefork.acorn.gradle.plugin-{VERSION}.pom"


def pom(group, artifact, version, more=""):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<project xmlns="http://maven.apache.org/POM/4.0.0">\n  <!-- do_not_remove: published-with-gradle-metadata -->\n'
            f"  <groupId>{group}</groupId>\n  <artifactId>{artifact}</artifactId>\n  <version>{version}</version>\n  {more}\n</project>\n").encode()


def released_files(version=VERSION):
    """The jars, POMs and the module file, as Gradle makes them."""
    base = f"{ARTIFACT}/{version}/acorn-{version}"
    files = {base + ".jar": b"the jar", base + "-sources.jar": b"the sources", base + ".pom": pom("org.framefork", "acorn", version)}
    described = [{"url": path.rpartition("/")[2], "sha256": hashlib.sha256(files[path]).hexdigest()} for path in (base + ".jar", base + "-sources.jar")]
    files[base + ".module"] = json.dumps({"variants": [{"name": "api", "files": described}, {"name": "without files"}]}).encode()
    marker = pom("org.framefork.acorn", "org.framefork.acorn.gradle.plugin", version, "<packaging>pom</packaging>").replace(b"published-with-gradle-metadata", b"")
    return files | {f"{MARKER}/{version}/org.framefork.acorn.gradle.plugin-{version}.pom": marker}


def with_checksums(files):
    return files | {path + "." + name: hashlib.new(name, content).hexdigest().encode() for path, content in files.items() for name in ("md5", "sha1")}


def with_invented_signatures(files):
    return files | {path + ".asc": b"-----BEGIN PGP SIGNATURE-----\n" for path in files if path.endswith((".jar", ".pom", ".module"))}


def zip_of(files):
    """In the form of pack.py. files: {path: content}, or pairs, to have a path twice."""
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, content in sorted(files.items()) if isinstance(files, dict) else files:
            archive.writestr(entry(path), content)
    return output.getvalue()


def entry(path, mode=0o100644):
    info = zipfile.ZipInfo(path, (1980, 1, 1, 0, 0, 0))
    info.create_system, info.external_attr = 3, mode << 16
    return info


class Key:
    """A throwaway signing key in a GNUPGHOME of its own."""

    def __init__(self, directory, name, *options, expire="never"):
        self.home = Path(directory) / name
        self.home.mkdir(mode=0o700)
        self.gpg(*options, "--quick-generate-key", f"{name} <{name}@example.com>", "ed25519", "sign", expire)
        self.fingerprint = next(line.split(":")[9] for line in self.gpg("--list-keys", "--with-colons").decode().splitlines() if line.startswith("fpr"))

    def gpg(self, *arguments, input=None):
        return subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "", *arguments], input=input, env=os.environ | {"GNUPGHOME": str(self.home)},
                              capture_output=True, check=True).stdout

    def public(self):
        return self.gpg("--armor", "--export", self.fingerprint)

    def signature(self, content, *options):
        return self.gpg(*options, "--armor", "--detach-sign", input=content)

    def sign(self, files, *options):
        """The files with their signatures. The checksum files get none."""
        return files | {path + ".asc": self.signature(content, *options) for path, content in files.items() if path.endswith((".jar", ".pom", ".module"))}

    def sign_like_jreleaser(self, files):
        signed = self.sign(files, "--digest-algo", "SHA1", "--allow-weak-digest-algos")
        return {path: content.replace(b"PGP SIGNATURE", b"PGP MESSAGE") if path.endswith(".asc") else content for path, content in signed.items()}

    def stop_agent(self):
        subprocess.run(["gpgconf", "--homedir", str(self.home), "--kill", "all"], check=True)


def library(signing_key="0" * 40):
    return Library(name="acorn", title="Acorn", summary="Grows.", settings_plugin="org.framefork.acorn", repository="framefork/acorn", repository_id=7, default_branch="main",
                   signing_key=signing_key, artifacts={ARTIFACT: "The acorn.", MARKER: "The plugin."}, maven_central_versions=[OLD_VERSION])


def configuration(keys, signing_key="0" * 40):
    return Configuration(signer_workflow=SIGNER, lock_digits=["0", "1"], libraries=[library(signing_key)], keys=Path(keys))


class FakeGh:
    """Puts a gh into PATH that prints one answer and writes down its arguments."""

    def __init__(self, answer="[]", exit_code=0, error=""):
        self.answer, self.exit_code, self.error = answer, exit_code, error

    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        (root / "answer").write_text(self.answer)
        (root / "error").write_text(self.error)
        (root / "gh").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{root}/arguments"\ncp "$3" "{root}/zip"\ncat "{root}/answer"\ncat "{root}/error" >&2\nexit {int(self.exit_code)}\n')
        (root / "gh").chmod(0o755)
        self.path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{self.path}"
        self.root = root
        return self

    def arguments(self):
        return (self.root / "arguments").read_text().splitlines()

    def __exit__(self, *_):
        os.environ["PATH"] = self.path
        self.directory.cleanup()


def attestation(repository_id=7, commit="c" * 40, signer=f"https://github.com/{SIGNER}@refs/heads/main"):
    return {"verificationResult": {"signature": {"certificate": {"sourceRepositoryIdentifier": str(repository_id), "sourceRepositoryDigest": commit, "buildSignerURI": signer}}}}
