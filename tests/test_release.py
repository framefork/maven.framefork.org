"""The complete check: that every part runs, and that only the listed old versions get the weaker rules."""
import contextlib
import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support
import origin
import release
from refused import Refused
from support import JAR, OLD_VERSION, VERSION, FakeGh, attestation

COMMIT = "c" * 40


class ReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.key = support.Key(directory.name, "key")
        cls.addClassCleanup(cls.key.stop_agent)
        (Path(directory.name) / f"{cls.key.fingerprint}.asc").write_bytes(cls.key.public())
        cls.configuration = support.configuration(directory.name, cls.key.fingerprint)

    def files(self, version=VERSION, by_jreleaser=False):
        files = support.with_checksums(support.released_files(version))
        return self.key.sign_like_jreleaser(files) if by_jreleaser else self.key.sign(files)

    def check(self, files, version=VERSION, gh=None, central=None):
        """gh: the answer of `gh attestation verify`. central: the files on Maven Central."""
        def fetch(path, size):
            return None if path not in central else central[path][:size + 1]
        with FakeGh(json.dumps([gh or {}]), exit_code=gh is None), mock.patch.object(origin, "fetch", fetch):
            return release.check(self.configuration, self.configuration.library("acorn"), version, COMMIT, support.zip_of(files))

    def test_new_version(self):
        files = self.files()
        self.assertEqual(self.check(files, gh=attestation()), files)

    def test_every_part_runs(self):
        files = self.files()
        for changed, version, gh, message in [
            (files, "2.0.0", attestation(), "no lock rules"),
            (files | {"../x": b""}, VERSION, attestation(), "not a plain relative path"),
            (files | {"x": b""}, VERSION, attestation(), "does not belong into a release"),
            (files | {JAR + ".asc": files[JAR.replace(".jar", ".pom.asc")]}, VERSION, attestation(), "not exactly one valid signature"),
            (files, VERSION, None, "no valid attestation"),
            (files, VERSION, attestation(commit="d" * 40), "not built from the commit"),
        ]:
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.check(changed, version, gh)

    def test_old_version_needs_no_attestation_and_may_use_sha1(self):
        files = self.files(OLD_VERSION, by_jreleaser=True)
        self.assertEqual(self.check(files, OLD_VERSION, central=files), files)

    def test_old_version_has_to_be_the_same_as_on_maven_central(self):
        files = self.files(OLD_VERSION, by_jreleaser=True)
        with self.assertRaisesRegex(Refused, "differs from the file on Maven Central"):
            self.check(files, OLD_VERSION, gh=attestation(), central={})

    def test_new_version_cannot_use_the_rules_for_old_ones(self):
        files = self.files(VERSION)
        with self.assertRaisesRegex(Refused, "no valid attestation"):
            self.check(files, central=files)
        with self.assertRaisesRegex(Refused, "not exactly one block PGP SIGNATURE"):
            self.check(self.files(VERSION, by_jreleaser=True), gh=attestation(), central=files)

    def test_versions_that_look_like_an_old_one(self):
        for version in ["0.1", "0.1.0.1", "0.1.0-rc-1", "0.1.1"]:
            files = self.files(version)
            with self.subTest(version):
                self.check(files, version, gh=attestation())
                with self.assertRaisesRegex(Refused, "no valid attestation"):
                    self.check(files, version, central=files)

    def test_key_that_was_revoked_after_the_release(self):
        files = self.files()
        with tempfile.TemporaryDirectory() as directory:
            certificate = self.key.home / "openpgp-revocs.d" / f"{self.key.fingerprint}.rev"
            revoked = support.Key(directory, "other")
            self.addCleanup(revoked.stop_agent)
            revoked.gpg("--import", input=self.key.public())
            revoked.gpg("--import", input=certificate.read_bytes().replace(b":-----BEGIN", b"-----BEGIN"))
            (Path(directory) / f"{self.key.fingerprint}.asc").write_bytes(revoked.gpg("--armor", "--export", self.key.fingerprint))
            changed = dataclasses.replace(self.configuration, keys=Path(directory))
            with FakeGh(json.dumps([attestation()])), contextlib.redirect_stdout(io.StringIO()):
                arguments = changed, changed.library("acorn"), VERSION, COMMIT, support.zip_of(files)
                self.assertEqual(release.check(*arguments, recorded=True), files)
                with self.assertRaisesRegex(Refused, "the key has been revoked"):
                    release.check(*arguments)

    def test_commit(self):
        files = self.files()
        for commit in ["", "main", "c" * 39, "c" * 41, "C" * 40, "c" * 40 + "\n", "--help"]:
            with self.subTest(commit), self.assertRaisesRegex(Refused, "is not the full hash of a commit"):
                release.check(self.configuration, self.configuration.library("acorn"), VERSION, commit, support.zip_of(files))


if __name__ == "__main__":
    unittest.main()
