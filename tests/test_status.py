import contextlib
import io
import os
import unittest
from unittest import mock

import support
import configuration
import records
import status
from fake_github import WithGitHub
from refused import Refused
from support import JAR, OLD_VERSION, VERSION

TAG = f"repos/framefork/acorn/releases/tags/v{VERSION}"


class StatusTest(WithGitHub):
    def setUp(self):
        super().setUp()
        for version in (OLD_VERSION, VERSION):
            self.add_release(version)
            self.record(version)

    def record(self, version):
        settings = configuration.load(self.root)
        path = self.root / records.path_of("acorn", version)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(records.derive(settings, settings.library("acorn"), version))

    def compare(self):
        self.save()
        return status.compare(configuration.load(self.root), self.root)

    def know_the_loss(self, *versions):
        file = self.root / "libraries.toml"
        lines = [line for line in file.read_text().splitlines() if not line.startswith("known_lost_releases")]
        lines.insert(lines.index('default_branch = "main"'), f"known_lost_releases = {list(versions)}")
        file.write_text("\n".join(lines))

    def releases(self):
        return self.state["api"]["repos/framefork/acorn/releases"]

    def remove_release(self, with_tag=True):
        api = self.state["api"]
        del api[TAG]
        for what, name in {"releases": "tag_name", "tags": "name"}.items():
            if what == "releases" or with_tag:
                api[f"repos/framefork/acorn/{what}"] = [entry for entry in api[f"repos/framefork/acorn/{what}"] if entry[name] != f"v{VERSION}"]

    def assert_one(self, kind, expected):
        report = self.compare()
        found = {name: lines for name, lines in vars(report).items() if lines}
        self.assertEqual({name: len(lines) for name, lines in found.items()}, {kind: 1}, found)
        self.assertRegex(found[kind][0], expected)

    def test_everything_fits(self):
        self.assertEqual(vars(self.compare()), {"errors": [], "lost": [], "warnings": [], "new": []})

    def test_replaced_zip(self):
        self.state["api"]["repos/framefork/acorn/releases"][0]["assets"][1]["digest"] = "sha256:" + "0" * 64
        self.assert_one("errors", "acorn 0.2.0: the zip of the release was replaced. The record has the SHA-256 [0-9a-f]{64}, GitHub has '0{64}'")

    def test_moved_tag(self):
        self.state["api"]["repos/framefork/acorn/tags"][0]["commit"]["sha"] = "d" * 40
        self.assert_one("errors", "acorn 0.2.0: the tag v0.2.0 was moved to 'd{40}'. The published files come from c{40}")

    def test_release_is_gone(self):
        self.remove_release()
        nowhere = "the release is gone from GitHub, and its version number is used up. The Maven repository does not have 20 of its 20 files either"
        self.assert_one("errors", nowhere)
        self.publish()
        self.assert_one("errors", "acorn 0.2.0: the release is gone .*the only copy of its files. Save them, and then add 0.2.0 to known_lost_releases in libraries.toml")
        for content in (b"another", b"the jar, and more"):
            self.write(f"public/{JAR}", content)
            self.assert_one("errors", f"does not have 1 of its 20 files either, for example {JAR}")

    def test_known_loss(self):
        self.remove_release()
        self.know_the_loss(VERSION)
        self.assert_one("errors", "does not have 20 of its 20 files either")
        self.publish()
        self.assert_one("lost", "acorn 0.2.0: the release is gone from GitHub, and its version number is used up. The Maven repository has the only copy of its files. Never empty the bucket")
        self.know_the_loss("0.3.0")
        with self.assertRaisesRegex(Refused, "acorn: 0.3.0 is in known_lost_releases, but was never published"):
            self.compare()

    def test_other_ways_to_lose_a_zip(self):
        self.publish()
        good = self.releases()[0]
        for change, message in [
            ({"draft": True}, "the release is gone from GitHub"),
            ({"assets": good["assets"][:1]}, "the release has no zip any more"),
            ({"assets": [good["assets"][1] | {"state": "starter"}]}, "the release has no zip any more"),
        ]:
            self.releases()[0] = good | change
            self.assert_one("errors", f"acorn 0.2.0: {message}")
        self.releases()[0] = good
        self.remove_release(with_tag=False)
        self.assert_one("errors", "the release is gone from GitHub")

    def test_outage_for_one_record(self):
        """The release of 0.1.0 is gone too, and its files are there."""
        self.publish()
        self.publish(OLD_VERSION)
        self.state["api"]["repos/framefork/acorn/releases"] = []
        real = status.missing_files

        def missing_files(record):
            if record["version"] == OLD_VERSION:
                raise Refused("cannot read it. Try again later")
            return real(record)
        with mock.patch.object(status, "missing_files", missing_files):
            errors = self.compare().errors
        self.assertEqual(len(errors), 2)
        self.assertRegex(errors[0], "acorn 0.1.0: .* and the Maven repository cannot be read. cannot read it. Try again later")
        self.assertRegex(errors[1], "acorn 0.2.0: .* has the only copy")

    def test_release_that_was_made_again_or_can_change(self):
        self.releases()[0]["published_at"] = "2026-12-30T00:00:00Z"
        self.assert_one("warnings", "acorn 0.2.0: the release has the date '2026-12-30T00:00:00Z', the record has 2026-12-20T10:11:12Z. Was it made again?")
        self.releases()[0] |= {"published_at": "2026-12-20T10:11:12Z", "immutable": False}
        self.assert_one("errors", "acorn 0.2.0: the release is not immutable.* empty update: echo '{}' . gh api --method PATCH repos/framefork/acorn/releases/5 --input -$")

    def test_new_release(self):
        (self.root / records.path_of("acorn", VERSION)).unlink()
        good = self.releases()[0]
        for tag in ("nightly", "0.3.0", "v1.0.0-RC1"):
            self.releases().append(good | {"tag_name": tag})
        self.assert_one("new", "acorn 0.2.0: released, but not published. `tools/new_release.py acorn 0.2.0` makes the pull request")
        self.releases()[0] = good | {"assets": good["assets"][:1]}
        self.assert_one("new", "acorn 0.2.0: released without maven-repository.zip, so it cannot be published")
        self.releases()[0] = good | {"assets": [good["assets"][1] | {"state": "starter"}]}
        self.assert_one("new", "acorn 0.2.0: released, but the upload of maven-repository.zip did not finish")

    def test_one_library_does_not_hide_the_others(self):
        self.configure("oak", "acorn")
        self.state["api"]["repos/framefork/acorn"]["id"] = 8
        self.state["api"]["repos/framefork/acorn/tags"][0]["commit"]["sha"] = "d" * 40
        errors = self.compare().errors
        self.assertEqual(len(errors), 2, errors)
        self.assertRegex(errors[0], "oak: not compared. framefork/oak does not exist")
        self.assertRegex(errors[1], "acorn 0.2.0: the tag")
        self.add_repository("oak", 7)
        self.assertEqual([error.split(":")[0] for error in self.compare().errors], ["acorn 0.2.0"])
        for answer in ({"tag_name": "v1"}, None):
            self.state["api"]["repos/framefork/oak/releases"] = [answer]
            errors = self.compare().errors
            self.assertRegex(errors[0], "oak: not compared. GitHub gave an answer that this check does not know")
            self.assertRegex(errors[1], "acorn 0.2.0: the tag")

    def run_main(self):
        self.save()
        summary = self.outside / "summary"
        summary.write_text("")
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), contextlib.redirect_stdout(io.StringIO()) as output:
            return status.main(self.root), output.getvalue(), summary.read_text()

    def test_report(self):
        counts = "Broken: {}, The Maven repository has the only copy: {}, Worth a look: 0, Released, but not published: 0\n"
        self.assertEqual(self.run_main(), (0, counts.format(0, 0), "# Records and releases\n\nEverything fits.\n"))
        self.publish()
        self.remove_release()
        code, output, summary = self.run_main()
        self.assertEqual(code, 1, "only a red run sends a mail")
        self.assertTrue(output.startswith("::error::acorn 0.2.0: the release is gone"), output)
        self.assertTrue(summary.startswith("# Records and releases\n\n## Broken\n\n- acorn 0.2.0: the release is gone"), summary)
        self.know_the_loss(VERSION)
        code, output, summary = self.run_main()
        self.assertEqual(code, 0)
        self.assertTrue(output.startswith("::warning::acorn 0.2.0: the release is gone") and output.endswith(counts.format(0, 1)), output)
        self.assertTrue(summary.startswith("# Records and releases\n\n## The Maven repository has the only copy\n\n- acorn 0.2.0: the release is gone"), summary)


if __name__ == "__main__":
    unittest.main()
