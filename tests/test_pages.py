"""Compares the pages with the files in tests/expected. After a wanted change, `python3 tests/test_pages.py --write` writes them again, and the pull request
shows the difference."""
import contextlib
import dataclasses
import io
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from unittest import mock

import support
import configuration
import pages
import records
from support import ARTIFACT, MARKER

EXPECTED = support.ROOT / "tests/expected"
HOSTILE = """<script>alert("1")</script> & 'x' $version"""


def record(library, version, published_at, *artifacts):
    files = {f"{artifact}/{version}/{artifact.rpartition('/')[2]}-{version}.pom": {"size": 1, "md5": "0" * 32} for artifact in artifacts}
    return {"library": library, "version": version, "tag": f"v{version}", "published_at": published_at, "files": files}


ACORN = [
    record("acorn", "0.9.0", "2026-01-02T03:04:05Z", ARTIFACT),  # the plugin did not exist yet
    record("acorn", "0.10.0", "2026-02-03T04:05:06Z", ARTIFACT, MARKER),
    record("acorn", "0.10.1", "2026-02-13T04:05:06Z", ARTIFACT),  # the plugin was left out
    record("acorn", "0.11.0-rc-1", "2026-03-04T05:06:07Z", MARKER),  # the last one with only the plugin, and not recommended
    record("acorn", "0.9.1", "2026-04-05T06:07:08Z", ARTIFACT),  # published after a higher version
]
OAK = [record("oak", "1.0.0", "2026-05-06T07:08:09Z", "org/framefork/oak/org.framefork.oak.gradle.plugin")]


def settings():
    acorn = support.library("E8457D2A038F2D3DAA2994120FDC1B69A9BFA044")
    oak = dataclasses.replace(acorn, title="Oak " + HOSTILE, summary=HOSTILE, repository="framefork/oak", repository_id=8, settings_plugin="org.framefork.oak",
                              artifacts={"org/framefork/oak/org.framefork.oak.gradle.plugin": HOSTILE, "org/framefork/oak": "Never published."})
    pine = dataclasses.replace(acorn, title="Pine", summary="Has no release yet.", repository="framefork/pine")
    return dataclasses.replace(support.configuration("keys"), libraries=[acorn, oak, pine])


def build():
    return pages.build(settings(), [*ACORN, *OAK])


def elements(content):
    """The pages are written so that they are XML too. So the parser finds every tag that is not closed and every character that is not escaped."""
    return list(ElementTree.fromstring(content).iter())


def png_size(content):
    assert content.startswith(b"\x89PNG\r\n\x1a\n") and b"IEND" in content[-8:]
    return struct.unpack(">II", content[16:24])


class PagesTest(unittest.TestCase):
    maxDiff = None

    def test_expected_files(self):
        output = {path: content for path, content in build().items() if path not in pages.ICON_NAMES}  # they are in the directory icons
        self.assertEqual(sorted(output), sorted(path.relative_to(EXPECTED).as_posix() for path in EXPECTED.rglob("*") if path.is_file()))
        for path, content in output.items():
            with self.subTest(path):
                self.assertEqual(content.decode(), (EXPECTED / path).read_text())

    def test_same_records_give_the_same_bytes(self):
        everything = [*ACORN, *OAK]
        for seed in range(10):
            random.Random(seed).shuffle(everything)
            self.assertEqual(pages.build(settings(), everything), build())

    def test_links(self):
        output = build()
        local = set()
        for path in output:
            if path.endswith(".html"):
                for element in elements(output[path]):
                    if (link := element.get("href")) is None:
                        continue
                    if link.startswith("/"):
                        local.add(link[1:] + ("index.html" if link.endswith("/") else ""))
                    else:
                        self.assertRegex(link, "^https://github.com/framefork(/|$)")
        self.assertEqual(local, {path for path in output if not path.endswith(".sha1")}, "every file has a link, and every link has a file")

    def test_nothing_is_loaded_and_nothing_runs(self):
        for path, content in build().items():
            if path.endswith(".html"):
                tags = {element.tag for element in elements(content)}
                self.assertLessEqual(tags, set("html head meta title link style body main footer h1 h2 p a code pre ul li details summary table thead tbody tr th td br".split()))
                self.assertFalse([name for element in elements(content) for name in element.attrib if name.startswith("on") or name in ("src", "style")])
                self.assertNotIn(b"url(", content.replace(b"url = uri(", b""))
                self.assertNotIn(b"@import", content)

    def test_icons(self):
        """Every page has them, and their addresses work from the page of a library too."""
        output = build()
        for path, content in output.items():
            if path.endswith(".html"):
                links = {element.get("rel"): element.get("href") for element in elements(content) if element.tag == "link"}
                self.assertEqual(links, {"icon": "/favicon.ico", "apple-touch-icon": "/apple-touch-icon.png"}, path)
        ico = output["favicon.ico"]
        self.assertEqual(struct.unpack("<HHH", ico[:6]), (0, 1, 3))
        for number, size in enumerate((16, 32, 48)):
            width, height, length, start = struct.unpack("<BB6xII", ico[6 + 16 * number:22 + 16 * number])
            self.assertEqual((width, height, png_size(ico[start:start + length])), (size, size, (size, size)))
        self.assertEqual(png_size(output["apple-touch-icon.png"]), (180, 180))
        self.assertLess(sum(len(output[name]) for name in pages.ICON_NAMES), 30_000)

    def test_icons_are_not_in_a_directory(self):
        """So they can never be the file of a version, or lie beside a page."""
        self.assertFalse([name for name in pages.ICON_NAMES if "/" in name])

    def test_every_text_is_escaped(self):
        for path in ("index.html", "oak/index.html"):
            content = build()[path].decode()
            self.assertNotIn("<script", content)
            self.assertIn("&lt;script&gt;alert(&quot;1&quot;)&lt;/script&gt; &amp; &#x27;x&#x27; $version", content)

    def test_metadata(self):
        output = build()
        versions = lambda artifact: [element.text for element in elements(output[f"{artifact}/maven-metadata.xml"]) if element.tag == "version"]
        self.assertEqual(versions(ARTIFACT), ["0.9.0", "0.9.1", "0.10.0", "0.10.1"])
        self.assertEqual(versions(MARKER), ["0.10.0", "0.11.0-rc-1"])

    def test_metadata_changes_only_for_artifacts_with_a_new_version(self):
        more = pages.build(settings(), [*ACORN, *OAK, record("acorn", "0.12.0", "2026-06-07T08:09:10Z", ARTIFACT)])
        changed = {path for path, content in more.items() if build()[path] != content}
        self.assertEqual(changed, {"acorn/index.html", f"{ARTIFACT}/maven-metadata.xml", f"{ARTIFACT}/maven-metadata.xml.sha1"})

    def withdraw(self, *versions):
        changed = settings()
        changed.libraries[0] = dataclasses.replace(changed.libraries[0], withdrawn={version: HOSTILE for version in versions})
        return pages.build(changed, [*ACORN, *OAK])

    def test_withdrawn_version(self):
        output = self.withdraw("0.10.1")
        metadata, before = output[f"{ARTIFACT}/maven-metadata.xml"].decode(), build()[f"{ARTIFACT}/maven-metadata.xml"].decode()
        self.assertEqual(metadata, before.replace("      <version>0.10.1</version>\n", "").replace("0.10.1", "0.10.0"))
        page = output["acorn/index.html"].decode()
        self.assertIn("version &quot;0.10.0&quot;", page)
        self.assertEqual(page.count("0.10.1"), 3, "its row, with the link to the release notes and the name of the link")
        self.assertIn("of 0.10.1\">Release notes</a>. Withdrawn: &lt;script&gt;", page)
        self.assertNotIn(b"0.10.1", output["index.html"])
        self.assertEqual({path for path, content in output.items() if build()[path] != content},
                         {"acorn/index.html", f"{ARTIFACT}/maven-metadata.xml", f"{ARTIFACT}/maven-metadata.xml.sha1"})

    def test_the_setup_block_needs_the_settings_plugin(self):
        """0.10.1 is newer than 0.10.0, but Gradle would not find the plugin in it."""
        block = lambda output: next(element.text for element in elements(output["acorn/index.html"]) if element.get("id") == "setup")
        self.assertIn('version "0.10.0"', block(build()))
        self.assertIn(b"<code>0.10.0</code>", build()["index.html"])
        self.assertIn('version "0.11.0-rc-1"', block(self.withdraw("0.10.0")))
        self.assertNotIn("acorn/index.html", self.withdraw("0.10.0", "0.11.0-rc-1"), "records.py refuses this, so it happens only while files are missing in the bucket")

    def test_last_updated_never_goes_back(self):
        """0.9.1 is the one that was published last."""
        self.assertIn(b"<lastUpdated>20260405060708</lastUpdated>", self.withdraw("0.9.1")[f"{ARTIFACT}/maven-metadata.xml"])

    def test_every_version_of_an_artifact_is_withdrawn(self):
        """The bucket has its old index, and nothing is ever deleted there. So there has to be a new one without versions."""
        output = self.withdraw("0.9.0", "0.9.1", "0.10.0", "0.10.1")
        self.assertEqual([element.tag for element in elements(output[f"{ARTIFACT}/maven-metadata.xml"])], ["metadata", "groupId", "artifactId", "versioning", "versions", "lastUpdated"])
        self.assertIn(b"Every version of it is withdrawn.", output["acorn/index.html"])

    def test_only_release_candidates(self):
        content = pages.build(settings(), [record("acorn", "0.1.0-rc-1", "2026-01-02T03:04:05Z", MARKER), record("acorn", "0.1.0-rc-2", "2026-01-03T03:04:05Z", MARKER)])["acorn/index.html"]
        self.assertIn(b"version &quot;0.1.0-rc-2&quot;", content)

    def test_no_release(self):
        output = pages.build(settings(), [])
        self.assertEqual(set(output), {"index.html", *pages.ICON_NAMES})
        self.assertIn(b"Nothing is published yet.", output["index.html"])
        self.assertNotIn(b"signatures-", output["index.html"], "there is no plugin yet that anybody could check")

    def test_the_instructions_of_the_start_page(self):
        """They are closed at first, and work without JavaScript. howto_build.py runs them."""
        every = elements(build()["index.html"])
        instructions = [element for element in every if element.tag == "details"]
        self.assertEqual([element.find("summary").text.split(":")[0] for element in instructions], ["Gradle", "Gradle", "Gradle", "Maven"], "the signatures of acorn and of oak")
        self.assertFalse([element for element in instructions if element.attrib])
        ids = [element.get("id") for element in every if element.get("id")]
        self.assertEqual(ids, ["gradle", "signatures-acorn", "signatures-oak", "maven-pom", "maven-config", "maven-groups"])

    def test_the_fingerprint_is_the_key_of_the_library(self):
        changed = settings()
        changed.libraries[0] = dataclasses.replace(changed.libraries[0], signing_key="0123456789ABCDEF" * 2 + "01234567")
        content = pages.build(changed, ACORN)["index.html"].decode()
        self.assertIn("<code>0123 4567 89AB CDEF 0123 4567 89AB CDEF 0123 4567</code>", content)
        self.assertNotIn("E845", content)

    def test_command(self):
        """Writes everything, the checksums included, and does not depend on the encoding of the machine."""
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(records, "load_all", lambda *_: [*ACORN, *OAK]), mock.patch.object(configuration, "load", lambda _: settings()), contextlib.redirect_stdout(io.StringIO()):
                pages.main(directory)
            self.assertEqual({path.relative_to(directory).as_posix(): path.read_bytes() for path in Path(directory).rglob("*") if path.is_file()}, build())
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-c",
                                     "import sys; sys.path.insert(0, 'tools'); import configuration, pages; pages.page('x', 'x', 'root.html', libraries='', signatures=''); configuration.load('.')"],
                                    cwd=support.ROOT, capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_this_repository(self):
        """The real configuration. Without its withdrawn versions, because the release here is invented."""
        real = configuration.load(support.ROOT)
        records.load_all(support.ROOT, real)
        for library in real.libraries:
            self.assertEqual([artifact for artifact in library.artifacts if not artifact.startswith("org/framefork/")], [], "the start page tells Gradle and Maven to ask only for this group")
        for library in real.libraries:
            changed = dataclasses.replace(real, libraries=[dataclasses.replace(library, withdrawn={})])
            elements(pages.build(changed, [record(library.name, "0.8.0", "2026-12-20T10:11:12Z", *library.artifacts)])[f"{library.name}/index.html"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        shutil.rmtree(EXPECTED, ignore_errors=True)
        for path, content in build().items():
            if path in pages.ICON_NAMES:
                continue
            (EXPECTED / path).parent.mkdir(parents=True, exist_ok=True)
            (EXPECTED / path).write_bytes(content)
    else:
        unittest.main()
