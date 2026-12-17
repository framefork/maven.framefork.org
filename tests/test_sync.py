"""The whole way from the records to the public address: list, prepare, upload and verify, with the real AWS CLI and the imitations of GitHub and R2."""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import unittest
from unittest import mock

import support
import bucket
import configuration
import fake_r2
import gradle_check
import pages
import prepare
import records
import release
import verify
from fake_github import WithGitHub
from refused import Refused
from support import ARTIFACT, JAR, MARKER, MARKER_POM, OLD_VERSION, POM, VERSION

METADATA = f"{ARTIFACT}/maven-metadata.xml"
ZIP = "framefork/acorn/releases/download/v{}/maven-repository.zip"
FOREVER = "public, max-age=31536000, immutable, no-transform"


def with_aws_cli(test):
    """The test starts the real AWS CLI. The others use an imitation, because the real one needs half a second for each file. The runner of GitHub has it."""
    test.with_aws_cli = True
    return unittest.skipUnless(shutil.which("aws") or os.environ.get("CI"), "the AWS CLI is not installed")(test)


class SyncTest(WithGitHub):
    def setUp(self):
        super().setUp()
        self.r2 = fake_r2.FakeR2([f"{ARTIFACT}/0", f"{MARKER}/0"])
        self.addCleanup(self.r2.close)
        if hasattr(getattr(self, self._testMethodName), "with_aws_cli"):
            self.r2.page_size = 1000  # each page starts the AWS CLI
        else:
            self.patch(mock.patch.object(bucket.Bucket, "call", fake_r2.quick_call))
        self.patch(mock.patch.object(verify, "PUBLIC", f"{self.r2.address}/public"))
        self.key = {"R2_ENDPOINT": self.r2.address, "R2_BUCKET": fake_r2.BUCKET, "R2_ACCESS_KEY_ID": fake_r2.KEY, "R2_SECRET_ACCESS_KEY": fake_r2.SECRET}
        self.listing, self.upload, self.outputs = self.outside / "listing.json", self.outside / "upload", {}

    def record(self, version):
        self.add_release(version)
        settings = configuration.load(self.root)
        path = self.root / records.path_of("acorn", version)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(records.derive(settings, settings.library("acorn"), version))

    def step(self, function, *arguments, **environment):
        """(None or the error, output). Each step runs with the variables that it has in the workflow."""
        base = {name: value for name, value in os.environ.items() if not name.startswith(("AWS_", "R2_"))}
        with mock.patch.dict(os.environ, base | environment, clear=True), contextlib.redirect_stdout(io.StringIO()) as output:
            try:
                code = function(*arguments)
                error = f"exit {code}" if code else None
            except (Refused, SystemExit) as e:
                error = str(e)
        return error, output.getvalue()

    def list(self):
        return self.step(bucket.main, "list", str(self.listing), **self.key)

    def prepare(self):
        shutil.rmtree(self.upload, ignore_errors=True)
        file = self.outside / "outputs"
        file.write_text("")
        result = self.step(prepare.main, str(self.listing), str(self.upload), self.root, GITHUB_OUTPUT=str(file))
        self.outputs = dict(line.split("=", 1) for line in file.read_text().splitlines())
        return result

    def put(self):
        return self.step(bucket.main, "upload", str(self.upload), **self.key)

    def verify(self):
        return self.step(verify.main, self.outputs["new"], self.outputs["broken"], self.root)

    def sync(self):
        """The errors of the three steps."""
        self.r2.requests.clear()
        errors = [self.list()[0], self.prepare()[0]]
        return [*errors, self.put()[0] if self.outputs.get("planned") == "true" else "skipped"]

    def expected(self, *versions):
        settings = configuration.load(self.root)
        known = [record for record in records.load_all(self.root, settings) if record["version"] in versions]
        return pages.build(settings, known) | {path: content for version in versions for path, content in self.files[version].items()}

    @with_aws_cli
    def test_without_any_record(self):
        """The first run of all. It writes only the root page and the icons, which can be replaced, and so shows whether the key works."""
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), [*pages.ICON_NAMES, "index.html"])
        self.assertIn(b"Nothing is published yet.", self.r2.contents()["index.html"])
        self.assertEqual(self.verify(), (None, "4 addresses checked, 0 problems\n"))
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), [])

    @with_aws_cli
    def test_first_upload(self):
        self.r2.page_size = 20
        self.record(OLD_VERSION)
        self.record(VERSION)
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.contents(), self.expected(OLD_VERSION, VERSION))
        self.assertEqual(json.loads(self.outputs["new"]), [f"acorn {OLD_VERSION}", f"acorn {VERSION}"])

        order = self.r2.uploads()
        last = lambda *paths: max(order.index(path) for path in paths)
        first = lambda *paths: min(order.index(path) for path in paths)
        old = lambda path: path.replace(VERSION, OLD_VERSION)
        poms, markers = [POM, old(POM)], [MARKER_POM, old(MARKER_POM)]
        files = [path for path in order if path.endswith((".jar", ".module", ".asc", ".md5", "0.sha1"))]
        self.assertEqual(len(files) > 20 and last(*files) < first(*poms), True)
        self.assertLess(last(*poms), first(*markers))
        self.assertEqual(order[-8:], [METADATA, f"{METADATA}.sha1", f"{MARKER}/maven-metadata.xml", f"{MARKER}/maven-metadata.xml.sha1", *pages.ICON_NAMES,
                                      "acorn/index.html", "index.html"])

        headers = {path: tuple(headers.values()) for path, (_, headers, _) in self.r2.files.items()}
        for path, expected in {
            JAR: ("application/java-archive", FOREVER), POM: ("application/xml", FOREVER), JAR.replace(".jar", ".module"): ("application/json", FOREVER),
            JAR + ".asc": ("text/plain", FOREVER), JAR + ".md5": ("text/plain", FOREVER), JAR + ".sha1": ("text/plain", FOREVER),
            METADATA: ("application/xml", "no-cache, no-transform"), f"{METADATA}.sha1": ("text/plain", "no-cache, no-transform"),
            "acorn/index.html": ("text/html; charset=utf-8", "public, max-age=300, no-transform"),
            "favicon.ico": ("image/x-icon", "public, max-age=86400, no-transform"), "apple-touch-icon.png": ("image/png", "public, max-age=86400, no-transform"),
        }.items():
            self.assertEqual(headers[path], expected, path)
        self.assertEqual(self.verify()[0], None)

    def test_second_run_changes_nothing(self):
        self.record(VERSION)
        self.sync()
        before = dict(self.r2.files)
        (self.served / ZIP.format(VERSION)).unlink()  # nothing is downloaded either
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.files, before)
        self.assertEqual(sorted((method, status) for method, path, status in self.r2.requests if method != "GET"), [("PUT", 409), ("PUT", 409)], "only the two tests of the locks")
        self.assertEqual(json.loads(self.outputs["new"]), [])

    def test_new_version(self):
        self.record(OLD_VERSION)
        self.sync()
        self.record(VERSION)
        self.assertEqual(self.sync(), [None] * 3)
        derived = set(pages.build(configuration.load(self.root), records.load_all(self.root, configuration.load(self.root))))
        self.assertEqual(set(self.r2.uploads()), set(self.files[VERSION]) | derived - set(pages.ICON_NAMES))
        self.assertEqual(self.r2.contents(), self.expected(OLD_VERSION, VERSION))

    def test_only_a_page_changes(self):
        self.record(VERSION)
        self.sync()
        file = self.root / "libraries.toml"
        file.write_text(file.read_text().replace("Grows.", "Grows fast."))
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), ["acorn/index.html", "index.html"])

    def icons(self):
        """A copy of the directory with the icons, which a test may change."""
        directory = self.outside / "icons"
        shutil.copytree(pages.ICONS, directory)
        self.patch(mock.patch.object(pages, "ICONS", directory))
        return directory

    def test_icons_come_into_a_bucket_without_them(self):
        """What the bucket is like before the first sync with icons: complete, with pages that do not link to any."""
        self.record(VERSION)
        real = pages.build
        with mock.patch.object(pages, "build", lambda *arguments: {path: content.replace(b"favicon", b"nothing") for path, content in real(*arguments).items() if path not in pages.ICON_NAMES}):
            self.assertEqual(self.sync(), [None] * 3)
        before = dict(self.r2.files)
        self.assertNotIn("favicon.ico", before)
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), [*pages.ICON_NAMES, "acorn/index.html", "index.html"])
        self.assertEqual({path: file for path, file in self.r2.files.items() if path not in self.r2.uploads()}, {path: file for path, file in before.items() if not path.endswith(".html")})
        self.assertEqual(json.loads(self.outputs["new"]), [])
        self.assertEqual(self.verify()[0], None)
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), [])

    def test_changed_icon(self):
        self.record(VERSION)
        directory = self.icons()
        self.sync()
        before = dict(self.r2.files)
        (directory / "favicon.ico").write_bytes(b"another icon")
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), ["favicon.ico"])
        self.assertEqual(self.r2.contents()["favicon.ico"], b"another icon")
        self.assertEqual({path for path in before if before[path] != self.r2.files[path]}, {"favicon.ico"})
        self.assertEqual(self.verify()[0], None)

    def test_icon_that_somebody_else_has_changed(self):
        """Like a page, it is written again. No build uses it."""
        self.record(VERSION)
        self.sync()
        self.r2.files["favicon.ico"] = (b"evil", {}, 0)
        self.assertIn("/favicon.ico has other bytes than expected", self.verify()[1])
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), ["favicon.ico"])
        self.assertEqual(self.verify()[0], None)

    def test_icon_is_missing(self):
        self.record(VERSION)
        directory = self.icons()
        self.sync()
        del self.r2.files["apple-touch-icon.png"]
        self.assertIn("/apple-touch-icon.png does not exist", self.verify()[1])
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), ["apple-touch-icon.png"])
        (directory / "favicon.ico").unlink()
        self.list()
        with self.assertRaises(FileNotFoundError):
            self.prepare()
        self.assertEqual((self.outside / "outputs").read_text(), "", "there is no plan, so nothing is uploaded")

    @with_aws_cli
    def test_killed_half_way(self):
        self.record(VERSION)
        self.list()
        self.prepare()
        process, count = [], iter(range(1000))

        def kill(_):
            if next(count) == 8:
                os.killpg(process[0].pid, signal.SIGKILL)
        self.r2.on_put = kill
        process.append(subprocess.Popen([sys.executable, "-B", support.ROOT / "tools/bucket.py", "upload", self.upload], env=os.environ | self.key, start_new_session=True,
                                        stdout=subprocess.DEVNULL))
        self.assertEqual(process[0].wait(), -signal.SIGKILL)
        self.r2.on_put = lambda _: None
        half = dict(self.r2.files)
        self.assertTrue(0 < len(half) < 20)
        self.assertFalse([path for path in half if path.endswith((".pom", ".xml", ".html"))], "nothing points to the new files yet")
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.contents(), self.expected(VERSION))
        self.assertEqual({path: self.r2.files[path] for path in half}, half, "they were not written again")
        self.assertEqual(json.loads(self.outputs["new"]), [f"acorn {VERSION}"], "so all of its files are verified")

    def test_stopped_between_metadata_and_its_checksum(self):
        self.record(OLD_VERSION)
        self.sync()
        old = self.r2.files[f"{METADATA}.sha1"]
        self.record(VERSION)
        self.sync()
        self.r2.files[f"{METADATA}.sha1"] = old
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.uploads(), [f"{METADATA}.sha1"])

    def test_rebuild_of_an_empty_bucket(self):
        self.record(OLD_VERSION)
        self.record(VERSION)
        self.sync()
        before = self.r2.contents()
        self.r2.files.clear()
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.contents(), before)

    def test_one_file_is_missing(self):
        self.record(VERSION)
        self.sync()
        del self.r2.files[JAR]
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual([request for request in self.r2.requests if request[0] == "PUT"][0], ("PUT", JAR, 200))
        self.assertEqual([status for method, _, status in self.r2.requests if method == "PUT"], [200, 409, 409], "one upload and two tests of the locks")

    def test_broken_releases_do_not_stop_the_others(self):
        self.record(OLD_VERSION)
        self.record(VERSION)
        zip_file = self.served / ZIP.format(VERSION)
        good = zip_file.read_bytes()
        changes = {
            "cannot be downloaded": None,
            "the zip on GitHub has the SHA-256": good[:-1] + b"x",
        }
        for message, content in changes.items():
            with self.subTest(message):
                self.r2.files.clear()
                zip_file.unlink() if content is None else zip_file.write_bytes(content)
                self.assertEqual(self.list()[0], None)
                error, output = self.prepare()
                self.assertEqual(error, "exit 1")
                self.assertRegex(output, f"::error::acorn 0.2.0 is not published: .*{message}")
                self.assertEqual((self.outputs["planned"], self.outputs["new"], self.outputs["broken"]), ("true", '["acorn 0.1.0"]', '["acorn 0.2.0"]'))
                self.assertEqual(self.put()[0], None)
                self.assertEqual(self.r2.contents(), self.expected(OLD_VERSION))
                self.assertEqual(self.verify()[0], None)
                zip_file.write_bytes(good)
        self.assertEqual(self.sync(), [None] * 3)
        self.assertEqual(self.r2.contents(), self.expected(OLD_VERSION, VERSION))

    def test_the_complete_check_runs_again(self):
        self.record(VERSION)
        self.state["attestations"].clear()
        self.save()
        self.list()
        self.assertIn("::error::acorn 0.2.0 is not published: no valid attestation", self.prepare()[1])

    def test_record_with_other_files_than_the_zip(self):
        self.record(VERSION)
        path = self.root / records.path_of("acorn", VERSION)
        path.write_text(path.read_text().replace('"size": 7', '"size": 8'))
        self.list()
        self.assertIn("the files in the zip are not the recorded ones", self.prepare()[1])

    def test_only_a_withdrawn_version_is_complete(self):
        self.record(OLD_VERSION)
        self.record(VERSION)
        (self.served / ZIP.format(VERSION)).unlink()
        with (self.root / "libraries.toml").open("a") as file:
            file.write(f'[library.withdrawn]\n"{OLD_VERSION}" = "bad"\n')
        self.assertEqual(self.sync(), [None, "exit 1", None])
        self.assertIn(b"<versions>\n    </versions>", self.r2.contents()[METADATA])
        self.assertNotIn("acorn/index.html", self.r2.files)

    def test_somebody_else_has_written_to_the_bucket(self):
        self.record(VERSION)
        self.sync()
        for path, content, message in [
            ("evil.html", b"x", "'evil.html' is in the bucket, but in no record"),
            ("favicon.png", b"x", "'favicon.png' is in the bucket, but in no record"),
            (f"{ARTIFACT}/0.3.0/acorn-0.3.0.jar", b"x", "is in the bucket, but in no record"),
            ("a\n::error::b", b"x", r"'a\n::error::b' is in the bucket, but in no record"),
            (JAR, b"the jaR", f"{JAR} has other bytes in the bucket than in the record"),
        ]:
            with self.subTest(path):
                before = dict(self.r2.files)
                self.r2.files[path] = (content, {}, 0)
                changed = dict(self.r2.files)
                (self.root / "libraries.toml").write_text((self.root / "libraries.toml").read_text().replace("Grows.", "Grows more."))  # something to upload
                error, _ = self.list(), self.prepare()
                errors = self.sync()
                self.assertIn(message, errors[1])
                self.assertNotIn("\n", errors[1])
                self.assertEqual((errors[2], self.r2.files), ("skipped", changed))
                self.r2.files = before

    def test_bucket_changes_between_the_steps(self):
        self.record(VERSION)
        self.list()
        self.prepare()
        self.r2.files["x"] = (b"x", {}, 0)
        self.assertIn("the bucket has changed since it was listed. Nothing was uploaded", self.put()[0])
        self.assertEqual(list(self.r2.files), ["x"])

    @with_aws_cli
    def test_missing_lock_rule(self):
        self.record(VERSION)
        self.r2.locks.remove(f"{MARKER}/0")
        error = self.sync()[2]
        self.assertRegex(error, f"^::error::{MARKER}/0.2.0/.*: no lock rule protects it. The answer was '.*PreconditionFailed.*'. Run tools/cloudflare_settings.py$")
        self.assertEqual(self.r2.contents(), self.expected(VERSION), "the test of the lock has changed nothing")

    @with_aws_cli
    def test_lost_answer(self):
        self.record(VERSION)
        self.r2.lose_answer_of = JAR
        self.assertEqual(self.sync(), [None] * 3)
        self.assertIn(("PUT", JAR, 409), self.r2.requests)
        self.assertEqual(self.r2.contents(), self.expected(VERSION))

    def test_somebody_writes_the_same_path_during_the_upload(self):
        """Even without a lock rule, the condition keeps the file that is there."""
        self.record(VERSION)
        self.r2.locks.clear()

        def intrude(path):
            if path == JAR:
                self.r2.files.setdefault(JAR, (b"evil", {}, 0))
        self.r2.on_put = intrude
        error = self.sync()[2]
        self.assertIn(f"cannot upload {JAR}: ", error)
        self.assertEqual(self.r2.contents()[JAR], b"evil")
        self.assertNotIn(POM, self.r2.files, "the next groups did not start")

    def test_file_that_changes_after_its_upload(self):
        self.record(VERSION)

        def intrude(path):
            if path == "index.html":
                self.r2.files[JAR] = (b"evil", {}, 0)
        self.r2.on_put = intrude
        self.assertIn(f"::error::{JAR}: the bucket does not have it as it should be after the upload", self.sync()[2])

    def test_the_test_of_the_lock_never_makes_a_file(self):
        self.record(VERSION)

        def remove(path):
            if path == "index.html":
                self.r2.files = {path: file for path, file in self.r2.files.items() if "/0.2.0/" not in path}
        self.r2.on_put = remove
        self.assertIn(f"{JAR}: the bucket does not have it", self.sync()[2])
        self.assertFalse([path for path in self.r2.files if "/0.2.0/" in path])

    @with_aws_cli
    def test_answer_that_is_not_a_listing(self):
        """The AWS CLI succeeds with all of them. Taken for an empty bucket, they would let the sync upload everything again, or hide a file of somebody else."""
        entry = "<Contents><Key>a</Key><Size>1</Size></Contents>"
        listing = lambda content, name=fake_r2.BUCKET: f"<?xml version='1.0'?><ListBucketResult><Name>{name}</Name>{content}</ListBucketResult>".encode()
        for content, message in [
            (b"<!DOCTYPE html><html><body>hello</body></html>", "the answer is not a listing of it. Is R2_ENDPOINT the address of the S3 API?"),
            (b"", "the answer is not a listing of it"),
            (b"<?xml version='1.0'?><Something><Else>1</Else></Something>", "the answer is not a listing of it"),
            (listing(""), "the answer is not a listing of it"),
            (listing("<IsTruncated>false</IsTruncated>", "another-bucket"), "the answer is not a listing of it"),
            (listing("<IsTruncated>false</IsTruncated>" + entry), "a file in the listing has no name, size or ETag"),
            (listing("<IsTruncated>true</IsTruncated>"), "the listing is not complete, and does not say how to go on"),
        ]:
            with self.subTest(content):
                self.r2.listings = [content]
                self.assertIn(message, self.list()[0])
        self.r2.listings = [listing("<IsTruncated>true</IsTruncated><NextContinuationToken>1</NextContinuationToken>")] * 3
        self.assertIn("does not say how to go on", self.list()[0])

    @with_aws_cli
    def test_the_server_cannot_ask_for_a_file(self):
        """The AWS CLI replaces an argument such as file:///proc/self/environ with the content of that file, which has the key in it."""
        page = "<?xml version='1.0'?><ListBucketResult><IsTruncated>true</IsTruncated><NextContinuationToken>{}</NextContinuationToken></ListBucketResult>"
        for token in ("file:///proc/self/environ", "fileb:///proc/self/environ", "--debug"):
            with self.subTest(token):
                self.r2.listings, self.r2.tokens = [page.format(token).encode(), page.format(token).encode()], []
                self.assertIn("does not say how to go on", self.list()[0])
                self.assertEqual(self.r2.tokens, [token])

    def test_answer_of_the_aws_cli_that_is_not_an_object(self):
        for answer in ([], None, "text", 1, {"IsTruncated": True, "NextContinuationToken": ["a"]}):
            with self.subTest(answer), mock.patch.object(bucket.Bucket, "call", lambda *_: (answer, None)):
                self.assertIn("cannot list the bucket", self.list()[0])

    def test_every_listing_is_checked(self):
        self.record(VERSION)
        self.list()
        self.prepare()
        self.r2.page_size = 1000
        real, broken = fake_r2.quick_call, []
        self.patch(mock.patch.object(bucket.Bucket, "call", lambda this, *arguments: ({}, None) if arguments[0] == "list-objects-v2" and broken and broken.pop(0) else real(this, *arguments)))
        broken[:] = [True]
        self.assertIn("is not a listing", self.put()[0])
        self.assertEqual(self.r2.uploads(), [], "nothing is uploaded before the first one is right")
        broken[:] = [False, True]
        self.assertIn("is not a listing", self.put()[0])
        self.assertEqual(self.r2.contents(), self.expected(VERSION))

    def test_bytes_that_get_damaged_on_the_way(self):
        """R2 refuses them before it stores them. A stored version file would be locked."""
        self.record(VERSION)
        for path in (JAR, "index.html"):
            with self.subTest(path):
                self.r2.files.clear()
                self.r2.damage = path
                self.assertIn(f"cannot upload {path}: 'An error occurred (BadDigest)", self.sync()[2])
                self.assertNotIn(path, self.r2.files)
        self.r2.damage = None
        self.assertEqual(self.sync(), [None] * 3)

    def test_failed_upload_beside_a_file_of_the_same_size(self):
        self.record(VERSION)
        self.r2.locks.clear()

        def intrude(path):
            if path == JAR:
                self.r2.files[JAR] = (b"the jaR", {}, 0)
        self.r2.on_put = intrude
        self.assertIn(f"cannot upload {JAR}: ", self.sync()[2])

    def test_what_the_log_says_about_the_locks(self):
        self.list()
        self.prepare()
        self.assertIn("No lock rule was tested, because there is no file of a version yet", self.put()[1])
        self.record(VERSION)
        self.list()
        self.prepare()
        self.assertIn("2 lock rules were tested, and hold", self.put()[1])

    def test_prepare_says_that_the_zip_is_recorded(self):
        """Then a key that was revoked since is only a warning, see test_release.py."""
        self.record(VERSION)
        with mock.patch.object(release, "check", wraps=release.check) as check:
            self.list()
            self.assertEqual(self.prepare()[0], None)
        self.assertEqual(check.call_args.kwargs, {"recorded": True})

    @with_aws_cli
    def test_key(self):
        for name in self.key:
            with mock.patch.dict(self.key, {name: ""}):
                self.assertEqual(self.list()[0], f"{name} is missing or empty")
        for address in ("http://[SECRET", "SECRET.r2.example.com", "SECRET", "ftp://SECRET", "https://"):
            with mock.patch.dict(self.key, {"R2_ENDPOINT": address}):
                self.assertEqual(self.list()[0], "R2_ENDPOINT is not an address like https://<account id>.r2.cloudflarestorage.com")
        with mock.patch.dict(self.key, {"R2_ACCESS_KEY_ID": "another"}):
            self.assertRegex(self.list()[0], "cannot list the bucket: .*InvalidAccessKeyId")

    @with_aws_cli
    def test_no_secret_in_a_message(self):
        """The account id is in the address. GitHub would hide only the complete address."""
        with mock.patch.dict(self.key, {"R2_ENDPOINT": "https://0123456789abcdef.r2.invalid", "R2_ACCESS_KEY_ID": "KEYID", "R2_SECRET_ACCESS_KEY": "SECRET"}), \
                mock.patch.dict(os.environ, {"AWS_MAX_ATTEMPTS": "1"}):
            real = bucket.Bucket.call
            self.patch(mock.patch.object(bucket.Bucket, "call", lambda this, *arguments: (this.environment.update(AWS_MAX_ATTEMPTS="1"), real(this, *arguments))[1]))
            error, output = self.list()
        self.assertIn("cannot list the bucket: ", error)
        self.assertIn("***/the-bucket", error, "the account is not behind the name of the bucket")
        (self.outside / "bin/aws").write_text("#!/bin/sh\necho 'the-bucket.0123456789abcdef.r2.invalid, 0123456789abcdef, the-key-id and the-secret-key' >&2\nexit 1\n")
        (self.outside / "bin/aws").chmod(0o755)
        with mock.patch.dict(self.key, {"R2_ENDPOINT": "https://0123456789abcdef.r2.invalid"}):
            self.assertEqual(self.list()[0], "cannot list the bucket: 'the-bucket.***, ***, *** and ***'")
        for secret in ("0123456789abcdef", "r2.invalid", "KEYID", "SECRET"):
            self.assertNotIn(secret, error + output)

    @with_aws_cli
    def test_settings_of_the_machine_are_not_used(self):
        self.patch(mock.patch.dict(os.environ, {"HOME": str(self.outside)}))
        (self.outside / ".aws").mkdir()
        (self.outside / ".aws/config").write_text("[default]\nendpoint_url = http://127.0.0.1:1\nregion = nowhere\ns3 =\n  use_accelerate_endpoint = true\n")
        (self.outside / ".aws/credentials").write_text("[default]\naws_access_key_id = wrong\naws_secret_access_key = wrong\n")
        self.key |= {"AWS_PROFILE": "nobody", "AWS_SESSION_TOKEN": "wrong"}
        self.assertEqual(self.list()[0], None)

    def test_prepare_has_no_key(self):
        """It works without one, and does not start the AWS CLI."""
        self.record(VERSION)
        self.list()
        self.r2.requests.clear()
        (self.outside / "bin/aws").write_text("#!/bin/sh\necho started >> " + str(self.outside / "aws-started"))
        (self.outside / "bin/aws").chmod(0o755)
        self.assertEqual(self.prepare()[0], None)
        self.assertEqual((self.r2.requests, (self.outside / "aws-started").exists()), ([], False))
        workflow = (support.ROOT / ".github/workflows/sync.yml").read_text()
        steps = {step.split("\n")[0].removeprefix("name: "): step for step in workflow.split("\n      - ")[1:]}
        self.assertEqual([name for name, step in steps.items() if "secrets." in step], ["List the bucket", "Upload"])
        self.assertEqual([step.count("python -B tools/bucket.py") for step in steps.values() if "secrets." in step], [1, 1])
        self.assertNotIn("secrets.", workflow.split("\n      - ")[0])

    def test_nothing_is_ever_deleted(self):
        self.record(VERSION)
        self.sync()
        self.assertFalse({method for method, _, _ in self.r2.requests} - {"GET", "PUT", "HEAD"})
        self.assertNotIn("delete", (support.ROOT / "tools/bucket.py").read_text().replace("never deletes", ""))

    def test_verify(self):
        self.record(OLD_VERSION)
        self.record(VERSION)
        self.sync()
        good = dict(self.r2.files)
        old_jar = JAR.replace(VERSION, OLD_VERSION)

        def problems(new="[]", **changes):
            self.r2.files = {path: file for path, file in (good | changes.get("files", {})).items() if file}
            self.outputs["new"] = new
            return self.verify()
        self.assertEqual(problems(), (None, "30 addresses checked, 0 problems\n"))
        self.assertIn(f"/{JAR} does not exist", problems(files={JAR: None})[1])
        self.assertIn(f"/{JAR} has other bytes than expected", problems(files={JAR: (b"the jar!", {}, 0)})[1])
        self.assertIn("/acorn/ has other bytes than expected", problems(files={"acorn/index.html": (b"x", {}, 0)})[1])
        self.assertIn(f"/{METADATA}.sha1 does not exist", problems(files={f"{METADATA}.sha1": None})[1])
        self.assertEqual(problems(files={old_jar: None})[0], None, "an old version is looked at only when it is new here")
        self.assertIn(f"/{old_jar} does not exist", problems('["acorn 0.1.0"]', files={old_jar: None})[1])
        self.assertIn("/0.0.0/missing.jar has to be a 404", problems(files={f"{ARTIFACT}/0.0.0/missing.jar": (b"<html>", {}, 0)})[1])
        for header in ({}, {"Cache-Control": "max-age=14400"}):
            error, output = problems(files={METADATA: (good[METADATA][0], header, 0)})
            self.assertEqual(error, "exit 1")
            self.assertIn(f"/{METADATA} has the header Cache-Control: ", output)


class GradleCheckTest(WithGitHub):
    def test_the_files_come_from_the_branch(self):
        """Not from a tag with the same name."""
        self.add_release(VERSION)
        settings = configuration.load(self.root)
        path = self.root / records.path_of("acorn", VERSION)
        path.parent.mkdir(parents=True)
        path.write_text(records.derive(settings, settings.library("acorn"), VERSION))
        urls, page = [], pages.build(settings, records.load_all(self.root, settings))["acorn/index.html"]
        with mock.patch.object(gradle_check, "LIBRARY", "acorn"), mock.patch.object(gradle_check, "build") as build, \
                mock.patch.object(gradle_check, "download", lambda url: urls.append(url) or page), contextlib.redirect_stdout(io.StringIO()):
            gradle_check.main("gradle", self.root)
        self.assertEqual(urls[:2], [f"https://raw.githubusercontent.com/framefork/acorn/refs/heads/main/docs/consumer/verification-{name}" for name in ("metadata.xml", "keyring.keys")])
        self.assertIn('version "0.2.0"', build.call_args.args[1])

    def test_workflow(self):
        workflow = (support.ROOT / ".github/workflows/sync.yml").read_text()
        self.assertIn("  group: sync-${{ github.ref }}\n", workflow)
        build = workflow[workflow.index("- name: Build with the block from the page"):]
        self.assertIn("if: needs.sync.outputs.new != '[]'\n", build)
        self.assertEqual(json.dumps([]), "[]", "what prepare.py writes when nothing is new")

    def test_the_sync_checks_out_the_branch(self):
        workflow = (support.ROOT / ".github/workflows/sync.yml").read_text()
        self.assertEqual([line.strip() for line in workflow.splitlines() if line.strip().startswith("ref:")], ["ref: refs/heads/main", "ref: ${{ needs.sync.outputs.commit }}"])

    def test_without_the_plugins(self):
        (self.root / "releases").mkdir()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            gradle_check.main("/no/such/gradle", self.root)
        self.assertIn("not published yet", output.getvalue())


if __name__ == "__main__":
    unittest.main()
