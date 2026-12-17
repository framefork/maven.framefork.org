"""TEMPORARY: goes together with tools/rename_exception.py."""
import shutil
import unittest
from unittest import mock

import support
import records
import rename_exception
from test_pull_request import PullRequestTest

OLD, NEW = rename_exception.OLD, rename_exception.NEW


class RenameExceptionTest(PullRequestTest):
    """The real ten records. What the release on GitHub gives is in self.derived, because the checks of a release have their own tests."""

    def setUp(self):
        super().setUp()
        shutil.copy(support.ROOT / "libraries.toml", self.root)
        shutil.copytree(support.ROOT / "releases" / NEW, self.root / "releases" / NEW)
        self.good = {path.stem: path.read_text() for path in (self.root / "releases" / NEW).iterdir()}
        self.derived = dict(self.good)
        self.patch(mock.patch.object(records, "derive", lambda settings, library, version: self.derived[version]))
        self.commit()
        self.git("branch", "--quiet", "renamed")
        for path in (self.root / "releases" / NEW).iterdir():
            path.write_text(path.read_text().replace(f'"library": "{NEW}"', f'"library": "{OLD}"'))
        (self.root / "releases" / NEW).rename(self.root / "releases" / OLD)
        self.commit()

    def rename(self):
        """Does the rename on a branch, so that a test can spoil it before the commit."""
        self.git("switch", "--quiet", "--force-create", "change", "main")
        shutil.rmtree(self.root / "releases")
        self.git("checkout", "--quiet", "renamed", "--", "releases")
        (self.root / "README.md").write_text("renamed\n")

    def new(self, version="0.7.3"):
        return self.root / "releases" / NEW / f"{version}.json"

    def old(self, version="0.7.3"):
        return self.root / "releases" / OLD / f"{version}.json"

    def test_exactly_these_ten(self):
        self.assertEqual(sorted(self.good), rename_exception.VERSIONS)
        self.rename()
        self.commit()
        self.assertEqual(self.check(), [f"releases/{NEW}/{version}.json" for version in rename_exception.VERSIONS])

    def test_records_are_still_compared_with_github(self):
        self.derived["0.4.0"] = self.good["0.4.0"].replace('"size": 180767', '"size": 180768')
        self.rename()
        self.commit()
        self.refuses(f"releases/{NEW}/0.4.0.json: the release on GitHub gives another record")

    def test_nothing_else_moves(self):
        def write(path, text):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        changed = self.good["0.7.3"].replace('"size": 192937', '"size": 192938')
        only_the_name = "only the name of the library may differ"
        never, mixed = "a record is added once as a regular file, and never changed or removed", "changes records and other files"
        for name, spoil, message in [
            ("a changed number", lambda: write(self.new(), changed), only_the_name),
            ("a changed line end", lambda: self.new().write_bytes(self.new().read_bytes().replace(b"\n", b"\r\n")), only_the_name),
            ("another space", lambda: write(self.new(), self.good["0.7.3"] + " "), only_the_name),
            ("the old name", lambda: write(self.new(), self.good["0.7.3"].replace(NEW, OLD, 1)), only_the_name),
            ("two that are swapped", lambda: (write(self.new("0.7.2"), self.good["0.7.1"]), write(self.new("0.7.1"), self.good["0.7.2"])), only_the_name),
            ("an eleventh new one", lambda: write(self.new("0.8.0"), self.good["0.7.3"]), mixed),
            ("one that is gone", lambda: self.new().unlink(), mixed),
            ("one that stays in the old directory", lambda: write(self.old(), self.good["0.7.3"]), mixed),
            ("one that did not move at all", lambda: (self.new().unlink(), self.git("checkout", "--quiet", "main", "--", f"releases/{OLD}/0.7.3.json")), mixed),
            ("another directory", lambda: (self.root / "releases" / NEW).rename(self.root / "releases/other"), mixed),
            ("a file next to them", lambda: write(self.root / "releases/notes.txt", "x"), mixed),
            ("an executable one", lambda: self.new().chmod(0o755), mixed),
            ("a link", lambda: (self.new().unlink(), self.new().symlink_to("0.7.2.json")), mixed),
        ]:
            for alone in (False, True):
                with self.subTest(name, alone=alone):
                    self.rename()
                    spoil()
                    if alone:
                        self.git("checkout", "--quiet", "main", "--", "README.md")
                    self.commit()
                    self.refuses(never if alone and message == mixed else message)

    def test_only_once(self):
        """After the merge, neither the way back nor a second move is possible, with or without other files."""
        self.git("branch", "--quiet", "old")
        self.rename()
        self.commit()
        self.git("branch", "--quiet", "--force", "main", "HEAD")
        for name, change in {
            "back": lambda: (shutil.rmtree(self.root / "releases"), self.git("checkout", "--quiet", "old", "--", "releases")),
            "a third name": lambda: (self.root / "releases" / NEW).rename(self.root / "releases/other"),
            "changed afterwards": lambda: self.new().write_text(self.good["0.7.3"] + " "),
            "removed": lambda: self.new().unlink(),
        }.items():
            for text, message in ("renamed\n", "never changed or removed"), ("more\n", "changes records and other files"):
                with self.subTest(name, message=message):
                    self.git("switch", "--quiet", "--force-create", "change", "main")
                    change()
                    (self.root / "README.md").write_text(text)
                    self.commit()
                    self.refuses(message)

    def test_old_directory_again(self):
        """The old name is no library any more."""
        self.rename()
        self.commit()
        self.git("branch", "--quiet", "--force", "main", "HEAD")
        self.git("switch", "--quiet", "--force-create", "change", "main")
        self.old().parent.mkdir()
        self.old().write_text(self.good["0.7.3"].replace(NEW, OLD, 1))
        self.commit()
        self.refuses("'gradle-plugins' is not a library")


del PullRequestTest  # so that unittest does not run it here again


if __name__ == "__main__":
    unittest.main()
