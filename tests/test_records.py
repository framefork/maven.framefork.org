import json
import os
import unittest

import support
import configuration
import records
from fake_github import COMMIT, WithGitHub
from refused import Refused
from support import ARTIFACT, JAR, MARKER, OLD_VERSION, POM, VERSION

TAG = f"repos/framefork/acorn/releases/tags/v{VERSION}"


class DeriveTest(WithGitHub):
    def derive(self, version=VERSION):
        self.save()
        settings = configuration.load(self.root)
        return records.derive(settings, settings.library("acorn"), version)

    def refuses(self, message, version=VERSION):
        with self.assertRaisesRegex(Refused, message):
            self.derive(version)

    def test_record_of_a_release(self):
        release = self.add_release()
        text = self.derive()
        record = json.loads(text)
        self.assertEqual({name: record[name] for name in record if name not in ("files", "zip")},
                         {"library": "acorn", "version": VERSION, "tag": f"v{VERSION}", "commit": COMMIT, "published_at": release["published_at"], "origin": "attestation"})
        asset = release["assets"][1]
        self.assertEqual(record["zip"], {"size": asset["size"], "sha256": asset["digest"].removeprefix("sha256:")})
        self.assertEqual(list(record["files"]), sorted(self.files[VERSION]))
        self.assertEqual(record["files"][JAR], {"size": 7, "md5": self.files[VERSION][JAR + ".md5"].decode()})
        self.assertEqual(record["files"][JAR + ".md5"]["size"], 32)
        self.assertIn(f'    "{JAR}": {{"size": 7, "md5": "', text)
        self.assertEqual(text.count("\n"), 14 + len(record["files"]))

    def test_old_version(self):
        self.add_release(OLD_VERSION)
        self.assertEqual(json.loads(self.derive(OLD_VERSION))["origin"], "maven-central")
        self.assertNotIn("attestation", [call[0] for call in self.calls()])

    def test_the_complete_check_runs(self):
        self.add_release()
        self.state["attestations"].clear()
        self.refuses("no valid attestation")
        self.add_release(files=self.files[VERSION] | {"x": b"x"})
        self.refuses("does not belong into a release")

    def test_the_commit_is_the_one_of_the_tag(self):
        self.add_release()
        self.state["api"][f"repos/framefork/acorn/commits/tags/v{VERSION}"] = {"sha": "d" * 40}
        self.refuses("the zip was not built from the commit d{40}")

    def test_release_without_its_tag(self):
        self.add_release()
        del self.state["api"][f"repos/framefork/acorn/commits/tags/v{VERSION}"]
        self.refuses("framefork/acorn has no tag v0.2.0")

    def test_another_repository_with_the_same_name(self):
        self.add_release()
        self.state["api"]["repos/framefork/acorn"]["id"] = 8
        self.refuses("framefork/acorn does not exist, or is not the repository with the id 7")
        del self.state["api"]["repos/framefork/acorn"]
        self.refuses("framefork/acorn does not exist")

    def test_no_release_or_no_zip(self):
        self.refuses("framefork/acorn has no published release v0.2.0")
        release = self.add_release()
        release["assets"][1]["state"] = "starter"  # the upload did not finish
        self.refuses("the release v0.2.0 of framefork/acorn has no maven-repository.zip")
        del release["assets"][1]
        self.refuses("has no maven-repository.zip")

    def test_the_download_is_not_what_github_says(self):
        asset = self.add_release()["assets"][1]
        good = dict(asset)
        for change in ({"digest": "sha256:" + "0" * 64}, {"digest": None}, {"size": good["size"] - 1}, {"size": good["size"] + 1}):
            with self.subTest(change):
                asset.clear()
                asset.update(good | change)
                self.refuses("the downloaded zip of framefork/acorn v0.2.0 is .*, but GitHub says")
        asset.update(good | {"size": 100 * 1024 * 1024 + 1})
        self.refuses("the zip has 104857601 bytes, the limit is 104857600")
        asset.update(good)
        (self.served / f"framefork/acorn/releases/download/v{VERSION}/maven-repository.zip").unlink()
        self.refuses("cannot be downloaded")

    def test_answers_that_are_not_known(self):
        for change in ({"assets": None}, {"assets": [{}]}, {"published_at": None}, {"published_at": "yesterday"}):
            with self.subTest(change):
                self.add_release()
                self.state["api"][TAG] = self.state["api"][TAG] | change
                self.refuses("GitHub gave an answer that this check does not know|not a record|published_at 'yesterday' is not valid")

    def test_version(self):
        for version in ("../x", "v0.2.0", "1.0.0"):
            self.refuses("expected a version like|no lock rules", version)

    def test_outage_of_github(self):
        self.add_release()
        self.state["failures"] = [{"output": "", "error": "gh: Server Error (HTTP 502)"}, {"output": "<html>", "error": ""}, {"output": "", "error": "gh: slow down (HTTP 429)"}]
        self.derive()
        self.state["failures"] = [{"output": "", "error": "gh: Server Error (HTTP 502)\n::error::x"}] * 4
        self.refuses(r"cannot read repos/framefork/acorn from GitHub: 'gh: Server Error \(HTTP 502\) ::error::x'. Try again later")
        self.state["failures"] = [{"output": "", "error": "gh: Forbidden (HTTP 403)"}]
        self.refuses("HTTP 403")


class ReadTest(WithGitHub):
    """A record in the repository is only text. Whatever derive() would not write is refused."""

    def setUp(self):
        super().setUp()
        self.add_release()
        self.settings = configuration.load(self.root)
        self.text = records.derive(self.settings, self.settings.library("acorn"), VERSION)
        self.path = self.root / records.path_of("acorn", VERSION)
        self.path.parent.mkdir(parents=True)

    def refuses(self, text, message):
        self.path.write_text(text)
        with self.assertRaisesRegex(Refused, message) as refused:
            records.load_all(self.root, self.settings)
        self.assertNotIn("\n", str(refused.exception))

    def changed(self, **changes):
        return records.text_of(json.loads(self.text) | changes)

    def test_good_records(self):
        self.assertEqual(records.load_all(self.root, self.settings), [])
        self.path.write_text(self.text)
        self.add_release(OLD_VERSION)
        (self.path.parent / f"{OLD_VERSION}.json").write_text(records.derive(self.settings, self.settings.library("acorn"), OLD_VERSION))
        self.assertEqual([record["version"] for record in records.load_all(self.root, self.settings)], [OLD_VERSION, VERSION])

    def test_withdrawn_versions(self):
        self.path.write_text(self.text)
        file = self.root / "libraries.toml"
        good = file.read_text()
        for versions, message in {("0.3.0",): "0.3.0 is withdrawn, but was never published", (VERSION,): "every version with the settings plugin is withdrawn"}.items():
            file.write_text(good + "[library.withdrawn]\n" + "".join(f'"{version}" = "broken"\n' for version in versions))
            with self.assertRaisesRegex(Refused, message):
                records.load_all(self.root, configuration.load(self.root))
        self.add_release(OLD_VERSION)
        (self.path.parent / f"{OLD_VERSION}.json").write_text(records.derive(self.settings, self.settings.library("acorn"), OLD_VERSION))
        self.assertEqual(len(records.load_all(self.root, configuration.load(self.root))), 2)

    def test_the_version_that_is_left_has_to_have_the_settings_plugin(self):
        self.add_release(OLD_VERSION)
        (self.path.parent / f"{OLD_VERSION}.json").write_text(records.derive(self.settings, self.settings.library("acorn"), OLD_VERSION))
        files = json.loads(self.text)["files"]
        self.path.write_text(self.changed(files={path: file for path, file in files.items() if not path.startswith(MARKER + "/")}))
        self.assertEqual(len(records.load_all(self.root, self.settings)), 2)
        with (self.root / "libraries.toml").open("a") as file:
            file.write(f'[library.withdrawn]\n"{OLD_VERSION}" = "broken"\n')
        with self.assertRaisesRegex(Refused, "every version with the settings plugin is withdrawn"):
            records.load_all(self.root, configuration.load(self.root))

    def test_other_form(self):
        for text in (self.text + "\n", self.text.replace('{"size"', '{ "size"', 1), self.text.replace('"tag"', '"more": 1,\n  "tag"'), json.dumps(json.loads(self.text)),
                     self.text.replace('"library": "acorn"', '"library": "oak",\n  "library": "acorn"')):
            self.refuses(text, "not in the form that new_release.py writes")
        for text in ("", "x", "[]", "{}", "null", "[" * 100_000, self.text.replace('"files"', '"file"'), self.text.replace('"md5"', '"md4"', 1),
                     self.text[:self.text.index('"files"')] + '"files": []\n}\n'):
            self.refuses(text, "not a record")

    def test_values(self):
        record = json.loads(self.text)
        for message, changes in [
            ("library is 'oak', expected acorn", {"library": "oak"}),
            ("version is '0.3.0', expected 0.2.0", {"version": "0.3.0"}),
            ("tag is '0.2.0', expected v0.2.0", {"tag": VERSION}),
            ("origin is 'maven-central', expected attestation", {"origin": "maven-central"}),
            (r"commit 'c+\\n::error::x' is not valid", {"commit": "c" * 40 + "\n::error::x"}),
            ("published_at '2026-12-20' is not valid", {"published_at": "2026-12-20"}),
            ("sha256 of the zip", {"zip": record["zip"] | {"sha256": "0" * 63}}),
            ("the size '0' is not valid", {"zip": record["zip"] | {"size": 0}}),
            ("the size 'True' is not valid", {"files": record["files"] | {JAR: {"size": True, "md5": "0" * 32}}}),
            ("md5 of a file", {"files": record["files"] | {JAR: {"size": 1, "md5": "0" * 31}}}),
            ("the record has no files", {"files": {}}),
            ("not a plain relative path", {"files": {"../x.jar": {"size": 1, "md5": "0" * 32}}}),
            ("not a record", {"commit": 5}),
        ]:
            with self.subTest(message):
                self.refuses(self.changed(**changes), message)

    def test_paths(self):
        files = json.loads(self.text)["files"]
        for message, removed, added in [
            ("the file itself or one of its .asc, .md5 and .sha1 is missing", JAR, None),
            ("the file itself or one of its .asc, .md5 and .sha1 is missing", JAR + ".asc", None),
            ("the file itself or one of its .asc, .md5 and .sha1 is missing", None, POM + ".sha256"),
            ("not a kind of file that is published", None, f"{ARTIFACT}/{VERSION}/acorn-{VERSION}.sh"),
            ("acorn may not publish there", None, f"org/framefork/oak/{VERSION}/oak-{VERSION}.jar"),
            ("not in the directory of version 0.2.0", None, f"{ARTIFACT}/0.3.0/acorn-0.3.0.jar"),
        ]:
            with self.subTest(message):
                more = {added + suffix: {"size": 1, "md5": "0" * 32} for suffix in ("", ".asc", ".md5", ".sha1")} if added and "sha256" not in added else {added: {"size": 1, "md5": "0" * 32}} if added else {}
                self.refuses(self.changed(files={path: file for path, file in files.items() if path != removed} | more), message)

    def test_place(self):
        self.path.write_text(self.text)
        for name in ("acorn/0.3.0.json", "oak/0.2.0.json", "acorn/2.0.0.json", "acorn/x/0.2.0.json", "0.2.0.json", "acorn/0.2.0.txt", "acorn/README"):
            with self.subTest(name):
                other = self.root / "releases" / name
                other.parent.mkdir(exist_ok=True)
                other.write_text(self.text)
                with self.assertRaisesRegex(Refused, "^'releases/"):
                    records.load_all(self.root, self.settings)
                other.unlink()

    def test_not_a_regular_file(self):
        (self.root / "elsewhere").write_text(self.text)
        self.path.symlink_to(self.root / "elsewhere")
        with self.assertRaisesRegex(Refused, "not a regular file"):
            records.load_all(self.root, self.settings)
        self.path.unlink()
        os.symlink(self.root / "keys", self.root / "releases/oak")
        with self.assertRaisesRegex(Refused, "'releases/oak': only"):
            records.load_all(self.root, self.settings)

    def test_large_or_not_text(self):
        self.refuses(self.text + " " * 1024 * 1024, "too large")
        self.path.write_bytes(b"\xff")
        with self.assertRaisesRegex(Refused, "not text"):
            records.load_all(self.root, self.settings)


if __name__ == "__main__":
    unittest.main()
