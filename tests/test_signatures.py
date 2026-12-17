import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

import support
import signatures
from refused import Refused

FILES = {"a/x-1.jar": b"the jar", "a/x-1.pom": b"the pom", "a/x-1.jar.md5": b"no signature is needed here"}
JAR, POM = "a/x-1.jar", "a/x-1.pom"


class SignaturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.directory = Path(directory.name)
        cls.keys = cls.directory / "keys"
        cls.keys.mkdir()
        cls.key, cls.other = cls.make_key("good"), cls.make_key("other")
        cls.signed = cls.key.sign(FILES)

    @classmethod
    def make_key(cls, name, *options, **more):
        key = support.Key(cls.directory, name, *options, **more)
        cls.addClassCleanup(key.stop_agent)
        (cls.keys / f"{key.fingerprint}.asc").write_bytes(key.public())
        return key

    def refuses(self, files, message, key=None):
        with self.assertRaisesRegex(Refused, message):
            signatures.check(files, (key or self.key).fingerprint, self.keys)

    def test_accepts_good_signatures(self):
        signatures.check(self.signed, self.key.fingerprint, self.keys)

    def test_gpgv_fails_after_a_good_signature(self):
        lines = f"NEWSIG\nSIG_ID x 2026-01-01 1\nGOODSIG x x\nVALIDSIG {self.key.fingerprint} 2026-01-01 1 0 4 0 22 10 00 {self.key.fingerprint}"
        output = "".join(f"[GNUPG:] {line}\n" for line in lines.splitlines()).encode()
        for code, problem in {0: None, 2: f"not exactly one valid signature by the key {self.key.fingerprint}"}.items():
            result = subprocess.CompletedProcess([], code, output)
            self.assertEqual(signatures.find_problem(result, self.key.fingerprint, signatures.SHA2), problem)

    def test_changed_file(self):
        self.refuses(self.signed | {JAR: b"the jaR"}, "a/x-1.jar.asc: not exactly one valid signature")

    def test_signature_of_another_file(self):
        self.refuses(self.signed | {JAR + ".asc": self.signed[POM + ".asc"]}, "a/x-1.jar.asc: not exactly one valid signature")

    def test_not_a_signature(self):
        for text in (b"", b"hello", self.key.public()):
            self.refuses(self.signed | {JAR + ".asc": text}, "a/x-1.jar.asc: not exactly one block PGP SIGNATURE")

    def test_message_that_brings_its_own_content(self):
        message = self.key.gpg("--armor", "--sign", input=b"signed, but not the jar")
        for text in (message, message.replace(b"PGP MESSAGE", b"PGP SIGNATURE"), self.key.gpg("--clearsign", input=b"signed, but not the jar")):
            self.refuses(self.signed | {JAR + ".asc": text}, "a/x-1.jar.asc: not exactly one (valid signature|block)")

    def test_two_signatures(self):
        for key in (self.key, self.other):
            self.refuses(self.signed | {JAR + ".asc": self.signed[JAR + ".asc"] + key.signature(FILES[JAR])}, "a/x-1.jar.asc: not exactly one block")

    def test_text_beside_the_signature(self):
        good = self.signed[JAR + ".asc"]
        for text in (b"hello\n" + good, good + b"hello\n", b"\n" + good, good + self.other.public(), self.key.gpg("--detach-sign", input=FILES[JAR])):
            self.refuses(self.signed | {JAR + ".asc": text}, "a/x-1.jar.asc: not exactly one block PGP SIGNATURE, or there is other text beside it")

    def test_text_mode(self):
        self.refuses(self.key.sign(FILES, "--textmode"), "not a signature of the exact bytes")

    def test_date_in_the_future(self):
        self.refuses(self.key.sign(FILES, "--faked-system-time", "20400101T000000!"), "the signature has a date in the future")

    def test_subkey(self):
        key = self.make_key("subkey")
        key.gpg("--quick-add-key", key.fingerprint, "ed25519", "sign", "never")
        (self.keys / f"{key.fingerprint}.asc").write_bytes(key.public())
        self.refuses(key.sign(FILES), f"signed by the key .* of {key.fingerprint}, expected {key.fingerprint} itself", key)
        signatures.check(key.sign(FILES, "--local-user", key.fingerprint + "!"), key.fingerprint, self.keys)

    def test_another_key(self):
        self.refuses(self.other.sign(FILES), "not exactly one valid signature")

    def test_another_key_in_the_same_key_file(self):
        self.key.gpg("--import", str(self.keys / f"{self.other.fingerprint}.asc"))
        file = self.keys / f"{self.key.fingerprint}.asc"
        only_one = file.read_bytes()
        self.addCleanup(file.write_bytes, only_one)
        file.write_bytes(self.key.gpg("--armor", "--export"))
        signatures.check(self.signed, self.key.fingerprint, self.keys)
        self.refuses(self.other.sign(FILES), f"signed by the key {self.other.fingerprint}")

    def test_expired_key(self):
        key = self.make_key("expired", "--faked-system-time", "20250101T000000!", expire="2025-03-01")
        signed = key.sign(FILES, "--faked-system-time", "20250102T000000!")
        self.refuses(signed, "the key has expired", key)
        self.accepts_only_if_recorded(signed, key, "the key has expired since the version was published")

    def accepts_only_if_recorded(self, signed, key, warning):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            signatures.check(signed, key.fingerprint, self.keys, recorded=True)
        self.assertEqual([line for line in output.getvalue().splitlines()], [f"::warning::{path}.asc: {warning}" for path in (JAR, POM)])
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(Refused, "not exactly one valid signature"):
            signatures.check(signed | {JAR: b"another jar"}, key.fingerprint, self.keys, recorded=True)

    def test_key_that_expired_excuses_nothing_else(self):
        key = self.make_key("expired-text", "--faked-system-time", "20250101T000000!", expire="2025-03-01")
        signed = key.sign(FILES, "--faked-system-time", "20250102T000000!", "--textmode")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(Refused, "not a signature of the exact bytes"):
            signatures.check(signed, key.fingerprint, self.keys, recorded=True)

    def test_revoked_key(self):
        key = self.make_key("revoked")
        signed = key.sign(FILES)
        certificate = key.home / "openpgp-revocs.d" / f"{key.fingerprint}.rev"
        certificate.write_text(certificate.read_text().replace(":-----BEGIN", "-----BEGIN"))
        key.gpg("--import", str(certificate))
        (self.keys / f"{key.fingerprint}.asc").write_bytes(key.public())
        self.refuses(signed, "the key has been revoked", key)
        self.accepts_only_if_recorded(signed, key, "the key has been revoked since the version was published")

    def test_sha1(self):
        self.refuses(self.key.sign(FILES, "--digest-algo", "SHA1", "--allow-weak-digest-algos"), "the signature uses SHA-1")

    def test_signatures_of_jreleaser_only_where_they_are_allowed(self):
        signed = self.key.sign_like_jreleaser(FILES)
        self.refuses(signed, "not exactly one block PGP SIGNATURE")
        signatures.check(signed, self.key.fingerprint, self.keys, by_jreleaser=True)
        with self.assertRaisesRegex(Refused, "not exactly one block PGP MESSAGE"):
            signatures.check(self.signed, self.key.fingerprint, self.keys, by_jreleaser=True)

    def test_missing_public_key(self):
        with self.assertRaisesRegex(Refused, "the public key keys/0+.asc is missing"):
            signatures.check(self.signed, "0" * 40, self.keys)

    def test_damaged_public_key(self):
        for number, content in enumerate([b"", b"hello", self.key.public()[:200], self.key.public() + self.other.public(), self.key.public().replace(b"\n\nm", b"\n\nn")], 1):
            (self.keys / f"{number:040}.asc").write_bytes(content)
            with self.subTest(content), self.assertRaisesRegex(Refused, "the public key keys/0+[0-9].asc is damaged"):
                signatures.check(self.signed, f"{number:040}", self.keys)


if __name__ == "__main__":
    unittest.main()
