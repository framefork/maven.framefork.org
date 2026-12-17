import functools
import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import support
import origin
import web
from refused import Refused
from support import OLD_VERSION, SIGNER, FakeGh, attestation

COMMIT = "c" * 40


class AttestationTest(unittest.TestCase):
    def check(self, *entries, **gh):
        with FakeGh(json.dumps(entries), **gh) as fake:
            origin.check_attestation(b"the zip", support.library(), SIGNER, COMMIT)
            return fake.arguments(), (fake.root / "zip").read_bytes()

    def test_accepts_and_asks_for_everything(self):
        arguments, data = self.check(attestation())
        self.assertEqual(data, b"the zip")
        del arguments[2]  # the temporary file
        self.assertEqual(arguments, ["attestation", "verify", "--format", "json", "--repo", "framefork/acorn", "--source-ref", "refs/heads/main",
                                     "--signer-workflow", SIGNER, "--deny-self-hosted-runners"])

    def test_one_of_several_is_enough(self):
        self.check(attestation(commit="d" * 40), attestation())

    def test_gh_refuses(self):
        with self.assertRaisesRegex(Refused, "no valid attestation of framefork/acorn/.*: 'HTTP 404: Not Found'"):
            self.check(exit_code=1, error="HTTP 404:\nNot Found")

    def test_other_repository_or_commit(self):
        for entries in [(), (attestation(repository_id=8),), (attestation(commit="d" * 40),), (attestation(repository_id=8), attestation(commit="d" * 40))]:
            with self.subTest(entries), self.assertRaisesRegex(Refused, "the zip was not built from the commit c+ of the repository with the id 7"):
                self.check(*entries)


    def test_where_the_signer_workflow_comes_from(self):
        for ref in ["refs/heads/main", "refs/tags/v0.8.0", "refs/tags/v1.0.0-rc-1"]:
            self.check(attestation(signer=f"https://github.com/{SIGNER}@{ref}"))
        good = f"https://github.com/{SIGNER}@refs/heads/main"
        for signer in [good.replace("main", "evil"), good + "2", good.replace("main", "main/x"), good.replace("heads", "tags"), good.replace("refs/heads/main", "refs/heads/v0.8.0"),
                       good.replace("refs/heads/main", "refs/tags/v0.8.0-evil"), good.replace("refs/heads/main", "refs/tags/0.8.0"), good.replace("refs/heads/main", "refs/pull/1/merge"),
                       good.replace("refs/heads/main", "d" * 40), good.replace("release.yml", "release-yml"), good.replace("acorn", "oak"), "x" + good, good + "\n", "", None]:
            with self.subTest(signer), self.assertRaisesRegex(Refused, "the signer workflow was used from"):
                self.check(attestation(signer=signer))

    def test_one_attestation_has_to_fit_in_all_points(self):
        evil = f"https://github.com/{SIGNER}@refs/heads/evil"
        self.check(attestation(signer=evil), attestation())
        with self.assertRaisesRegex(Refused, "the signer workflow was used from"):
            self.check(attestation(signer=evil), attestation(commit="d" * 40))

    def test_answer_of_gh_that_is_not_known(self):
        for entry in [{}, "x", {"verificationResult": None}, attestation()["verificationResult"]]:
            with self.subTest(entry), self.assertRaisesRegex(Refused, "gave an answer that this check does not know"):
                self.check(entry)


class Central(http.server.SimpleHTTPRequestHandler):
    failures = []  # the next answers, a status or raw bytes, before the files are delivered again

    def do_GET(self):
        answer = self.failures.pop(0) if self.failures else None
        if answer is None:
            super().do_GET()
        elif isinstance(answer, int):
            self.send_error(answer)
        else:
            self.wfile.write(answer)

    def log_message(self, *_):
        pass


class MavenCentralTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.central = Path(directory.name)
        self.files = support.with_invented_signatures(support.with_checksums(support.released_files(OLD_VERSION)))
        for path, data in self.files.items():
            (self.central / path).parent.mkdir(parents=True, exist_ok=True)
            (self.central / path).write_bytes(data)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Central, directory=directory.name))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for name, value in {(origin, "MAVEN_CENTRAL"): f"http://127.0.0.1:{server.server_port}", (web, "RETRY_SECONDS"): 0}.items():
            patch = mock.patch.object(*name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def check(self, files, version=OLD_VERSION):
        origin.check_maven_central(files, support.library(), version)

    def test_accepts_the_same_files(self):
        self.check(self.files)

    def test_a_version_that_is_not_in_the_list(self):
        with self.assertRaisesRegex(Refused, "acorn 0.2.0 is not in maven_central_versions"):
            self.check(self.files, "0.2.0")

    def test_every_single_file_is_compared(self):
        for path, data in self.files.items():
            for changed in (data[:-1], data + b"x", data[:-1] + b"\0"):
                with self.subTest(path), self.assertRaisesRegex(Refused, "differs from the file on Maven Central"):
                    self.check(self.files | {path: changed})

    def test_file_that_maven_central_does_not_have(self):
        with self.assertRaisesRegex(Refused, "x.jar: differs from the file on Maven Central, or is not there"):
            self.check(self.files | {"x.jar": b"x"})

    def test_missing_artifact(self):
        marker = next(path for path in self.files if path.endswith("gradle.plugin-0.1.0.pom"))
        with self.assertRaisesRegex(Refused, "is on Maven Central, but not in the zip"):
            self.check({path: data for path, data in self.files.items() if not path.startswith(marker)})
        for path in self.central.rglob("*.gradle.plugin-0.1.0.pom*"):
            path.unlink()
        self.check({path: data for path, data in self.files.items() if not path.startswith(marker)})  # an artifact that did not exist yet

    def test_broken_answer_is_not_a_difference(self):
        for answer in [b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n64\r\nshort", b"not HTTP\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n"]:
            with self.subTest(answer):
                with mock.patch.object(Central, "failures", [answer]):
                    self.check(self.files)
                with mock.patch.object(Central, "failures", [answer] * 4), self.assertRaisesRegex(Refused, "cannot read http://127.0.0.1:.*: .*Try again later"):
                    self.check(self.files)

    def test_outage_is_not_a_missing_file(self):
        with mock.patch.object(Central, "failures", [503, 429]):
            self.check(self.files)
        with mock.patch.object(Central, "failures", [503] * 4), self.assertRaisesRegex(Refused, "cannot read http://127.0.0.1:.*: HTTP 503. Try again later"):
            self.check(self.files)
        with mock.patch.object(origin, "MAVEN_CENTRAL", "http://127.0.0.1:1"), self.assertRaisesRegex(Refused, "cannot read .*refused"):
            self.check(self.files)


if __name__ == "__main__":
    unittest.main()
