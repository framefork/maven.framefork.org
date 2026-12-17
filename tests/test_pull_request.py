"""new_release.py and the check of its pull request, with real git repositories: origin, the checkout of the maintainer, and the merge that GitHub makes."""
import contextlib
import io
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import support
import check_pull_request
import new_release
import records
from fake_github import WithGitHub
from refused import Refused
from support import OLD_VERSION, VERSION

PATH, OLD_PATH = records.path_of("acorn", VERSION), records.path_of("acorn", OLD_VERSION)


class PullRequestTest(WithGitHub):
    def setUp(self):
        super().setUp()
        (self.outside / "gitconfig").write_text("[user]\nname = Test\nemail = test@example.com\n[init]\ndefaultBranch = main\n[diff]\nnoprefix = true\nrenames = copies\n")
        self.patch(mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.outside / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}))
        self.git("init", "--quiet", "--bare", str(self.outside / "origin"))
        self.git("init", "--quiet")
        (self.root / "README.md").write_text("text\n")
        self.commit()
        self.git("remote", "add", "origin", str(self.outside / "origin"))
        self.git("push", "--quiet", "origin", "main")
        self.add_release()

    def git(self, *arguments):
        return subprocess.run(["git", "-C", self.root, *arguments], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "x")

    def new_release(self, *arguments):
        """Afterwards the new branch is checked out, so that a test can go on with it."""
        before = set(self.git("branch", "--format=%(refname:short)").splitlines())
        output = self.run_new_release(*arguments)
        self.git("switch", "--quiet", *(set(self.git("branch", "--format=%(refname:short)").splitlines()) - before))
        return output

    def run_new_release(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            new_release.main(arguments, self.root)
        return output.getvalue()

    def check(self):
        """Merges the checked out branch into main like GitHub does, and compares the merge with its first parent."""
        self.git("switch", "--quiet", "--detach")
        branch = self.git("rev-parse", "HEAD")
        self.git("switch", "--quiet", "--detach", "main")
        self.git("merge", "--quiet", "--no-ff", "--no-edit", branch)
        with contextlib.redirect_stdout(io.StringIO()):
            return check_pull_request.check("HEAD^1", self.root)

    def refuses(self, message):
        with self.assertRaisesRegex(Refused, message) as refused:
            self.check()
        self.assertNotIn("\n", str(refused.exception))


class NewReleaseTest(PullRequestTest):
    def refuses(self, message, *arguments):
        before = self.git("rev-parse", "HEAD"), self.git("branch", "--format=%(refname)"), self.git("status", "--porcelain")
        with self.assertRaisesRegex(Refused, message):
            self.run_new_release(*arguments)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("branch", "--format=%(refname)"), self.git("status", "--porcelain")), before)

    def test_prints_the_commands(self):
        output = self.new_release("acorn", VERSION)
        self.assertIn("git push origin refs/heads/publish/acorn-0.2.0:refs/heads/publish/acorn-0.2.0\ngh pr create --base main --head publish/acorn-0.2.0 --title 'Publish acorn 0.2.0' --body 'Merging", output)
        self.assertEqual(self.git("ls-remote", "--heads", "origin").count("refs/heads/"), 1)
        self.assertNotIn("pr", [call[0] for call in self.calls()])
        self.assertEqual(self.git("show", "--name-only", "--format=%s"), f"Publish acorn 0.2.0\n\n{PATH}")
        self.assertEqual(self.check(), [PATH])

    def test_opens_the_pull_request_of_several_versions(self):
        self.add_release(OLD_VERSION)
        self.new_release("--open", "acorn", OLD_VERSION, VERSION)
        self.assertIn("refs/heads/publish/acorn-0.1.0-and-1-more", self.git("ls-remote", "--heads", "origin"))
        call = self.calls()[-1]
        self.assertEqual(call[:6], ["pr", "create", "--base", "main", "--head", "publish/acorn-0.1.0-and-1-more"])
        self.assertEqual(call[7], "Publish acorn 0.1.0, 0.2.0")
        self.assertEqual(self.check(), [OLD_PATH, PATH])

    def test_failed_command(self):
        self.state["pull request"] = 1
        self.save()
        with self.assertRaisesRegex(Refused, "this command failed"):
            self.run_new_release("--open", "acorn", VERSION)

    def test_one_bad_version_stops_everything(self):
        self.refuses("no published release v0.3.0", "acorn", VERSION, "0.3.0")
        self.refuses("twice", "acorn", VERSION, VERSION)
        self.refuses("expected a version like", "acorn", f"v{VERSION}")
        self.refuses("'oak' is not a library", "oak", VERSION)

    def refuse_commits(self):
        """Like a missing key for signing."""
        hook = self.root / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho no >&2\nexit 1\n")
        hook.chmod(0o755)
        return hook

    def test_commit_that_fails(self):
        """Afterwards everything is as before, and the next try works."""
        self.git("tag", "main")  # then the name of the branch alone is ambiguous
        hook = self.refuse_commits()
        self.refuses("git commit failed: 'no'. Nothing was changed", "acorn", VERSION)
        with mock.patch.object(Path, "write_text", side_effect=OSError("the disk is full")):
            self.refuses("^the disk is full. Nothing was changed$", "acorn", VERSION)
        real = new_release.git

        def interrupted(*arguments, **more):
            if arguments[0] == "commit":
                raise KeyboardInterrupt
            return real(*arguments, **more)
        with mock.patch.object(new_release, "git", interrupted):
            self.refuses("^interrupted. Nothing was changed$", "acorn", VERSION)
        self.assertEqual(self.git("worktree", "list").count("\n"), 0)
        hook.unlink()
        self.new_release("acorn", VERSION)

    def test_work_of_the_maintainer_during_the_checks(self):
        """The checks take a while. Whatever happens in the checkout meanwhile stays there, and does not get into the commit."""
        real = records.derive

        def derive(*arguments):
            (self.root / "README.md").write_text("edited\n")
            (self.root / "staged.txt").write_text("new\n")
            self.git("add", "staged.txt")
            return real(*arguments)
        hook = self.refuse_commits()
        for fails in (True, False):
            with self.subTest(fails=fails), mock.patch.object(records, "derive", derive):
                if fails:
                    with self.assertRaisesRegex(Refused, "Nothing was changed"):
                        self.run_new_release("acorn", VERSION)
                    hook.unlink()
                else:
                    self.run_new_release("acorn", VERSION)
                self.assertEqual(self.git("symbolic-ref", "HEAD"), "refs/heads/main")
                self.assertEqual(self.git("status", "--porcelain"), "M README.md\nA  staged.txt")
                self.assertEqual((self.root / "README.md").read_text(), "edited\n")
            self.git("reset", "--quiet", "--hard")
        self.assertEqual(self.git("diff-tree", "-r", "--name-only", "main", "publish/acorn-0.2.0"), PATH)

    def test_branch_that_appears_during_the_checks(self):
        real = records.derive

        def derive(*arguments):
            self.git("branch", "publish/acorn-0.2.0")
            return real(*arguments)
        with mock.patch.object(records, "derive", derive), self.assertRaisesRegex(Refused, "git worktree failed"):
            self.run_new_release("acorn", VERSION)
        self.assertIn("publish/acorn-0.2.0", self.git("branch"), "it is not ours, so it stays")

    def test_branch_of_an_earlier_run(self):
        self.git("branch", "publish/acorn-0.2.0")
        self.refuses("the branch publish/acorn-0.2.0 exists already, from an earlier run. If nobody needs it: git branch -D publish/acorn-0.2.0", "acorn", VERSION)
        self.assertFalse((self.outside / "calls").exists(), "this comes before the long checks")

    def test_other_branches_on_origin(self):
        """Only main counts, whatever else is there and whatever is checked out."""
        self.git("switch", "--quiet", "--create", "aaa")
        (self.root / "README.md").write_text("other\n")
        self.commit()
        self.git("push", "--quiet", "--set-upstream", "origin", "aaa")
        self.git("reset", "--quiet", "--hard", "main")
        self.new_release("acorn", VERSION)

    def test_tags_with_the_names_of_the_branches(self):
        """Somebody who may only write to the repository can create them. Git takes a tag first if a name fits both."""
        (self.root / "README.md").write_text("other\n")
        self.commit()
        self.git("push", "--quiet", "origin", "HEAD:refs/tags/main", "HEAD:refs/tags/publish/acorn-0.2.0")
        self.git("tag", "publish/acorn-0.2.0")
        self.git("reset", "--quiet", "--hard", "HEAD^")
        self.run_new_release("--open", "acorn", VERSION)
        self.assertIn("refs/heads/publish/acorn-0.2.0", self.git("ls-remote", "--heads", "origin"))

    def test_state_of_the_checkout(self):
        (self.root / "README.md").write_text("changed\n")
        self.refuses("there are uncommitted changes", "acorn", VERSION)
        self.commit()
        self.refuses("not at the newest main of origin", "acorn", VERSION)
        self.git("push", "--quiet", "origin", "main")
        self.git("switch", "--quiet", "--detach", "HEAD^")
        self.refuses("not at the newest main of origin", "acorn", VERSION)

    def test_record_that_exists(self):
        self.new_release("acorn", VERSION)
        self.git("push", "--quiet", "origin", "HEAD:main")
        self.refuses("acorn 0.2.0 has a record already", "acorn", VERSION)


class CheckTest(PullRequestTest):
    def test_without_records(self):
        self.git("switch", "--quiet", "--create", "docs")
        (self.root / "README.md").write_text("better\n")
        self.commit()
        self.assertEqual(self.check(), [])

    def with_published(self):
        """A main that has the record already, and a branch on it."""
        self.new_release("acorn", VERSION)
        self.git("branch", "--quiet", "--force", "main", "HEAD")
        self.git("switch", "--quiet", "--create", "change")

    def test_base_that_is_not_there(self):
        """For example a checkout without history. It must not look like a pull request without changes."""
        for base in ("HEAD^1", "HEAD~5", "nothing"):
            with self.subTest(base), self.assertRaisesRegex(Refused, "git diff-tree failed"):
                check_pull_request.check(base, self.root)

    def test_record_that_does_not_fit_the_release(self):
        self.new_release("acorn", VERSION)
        text = (self.root / PATH).read_text()
        for before, after in [('"size": 7', '"size": 8'), ("2026-12-20", "2026-12-21"), ("c" * 40, "d" * 40)]:
            with self.subTest(after):
                self.git("switch", "--quiet", "--force-create", "wrong", "publish/acorn-0.2.0")
                (self.root / PATH).write_text(text.replace(before, after))
                self.commit()
                self.refuses("the release on GitHub gives another record")

    def test_release_that_is_not_there_any_more(self):
        self.new_release("acorn", VERSION)
        del self.state["api"][f"repos/framefork/acorn/releases/tags/v{VERSION}"]
        self.save()
        self.refuses("no published release v0.2.0")

    def test_records_and_other_files(self):
        self.new_release("acorn", VERSION)
        (self.root / "README.md").write_text("more\n")
        self.commit()
        self.refuses("changes records and other files")

    def test_published_records_never_change(self):
        changes = {
            "changed": lambda: (self.root / PATH).write_text((self.root / PATH).read_text().replace('"size": 7', '"size": 8')),
            "removed": lambda: (self.root / PATH).unlink(),
            "renamed": lambda: (self.root / PATH).rename(self.root / "releases/acorn/0.2.1.json"),
            "executable": lambda: (self.root / PATH).chmod(0o755),
            "replaced by a link": lambda: ((self.root / PATH).unlink(), (self.root / PATH).symlink_to("/etc/passwd")),
        }
        self.with_published()
        for name, change in changes.items():
            with self.subTest(name):
                self.git("switch", "--quiet", "--force-create", "change", "main")
                change()
                self.commit()
                self.refuses("a record is added once as a regular file, and never changed or removed")

    def test_new_file_that_is_not_a_record(self):
        for name in ("releases", "releases/acorn/README.md", "releases/acorn/x\n::error::y.json"):
            with self.subTest(name):
                self.git("switch", "--quiet", "--force-create", "other", "main")
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                (self.root / name).write_text("x")
                self.commit()
                self.refuses("only releases/<library>/<version>.json belongs there|expected a version like")

    def test_submodule_in_the_directory_of_the_records(self):
        """Git can be told in .gitmodules to say nothing about a submodule."""
        (self.root / ".gitmodules").write_text('[submodule "x"]\npath = releases/acorn\nurl = https://example.com/x\nignore = all\n')
        self.git("add", ".gitmodules")
        self.git("commit", "--quiet", "--message", "x")
        self.git("push", "--quiet", "origin", "main")
        self.git("switch", "--quiet", "--create", "other")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},releases/acorn")
        self.git("commit", "--quiet", "--message", "x")
        self.refuses("a record is added once as a regular file")

    def test_directory_that_differs_only_in_case(self):
        """On macOS and Windows it is the same directory."""
        for name in ("Releases/acorn/0.3.0.json", "RELEASES"):
            with self.subTest(name):
                self.git("switch", "--quiet", "--force-create", "other", "main")
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                (self.root / name).write_text("x")
                self.commit()
                self.refuses("differs from releases/ only in upper and lower case")

    def test_new_executable_record(self):
        self.new_release("acorn", VERSION)
        (self.root / PATH).chmod(0o755)
        self.commit()
        self.refuses("as a regular file")

    def test_known_loss_of_a_version_that_was_never_published(self):
        self.with_published()
        file = self.root / "libraries.toml"
        good = file.read_text()
        file.write_text(good.replace('default_branch = "main"', 'default_branch = "main"\nknown_lost_releases = ["0.2.0"]'))
        self.commit()
        self.assertEqual(self.check(), [])
        self.git("switch", "--quiet", "change")
        file.write_text(good.replace('default_branch = "main"', 'default_branch = "main"\nknown_lost_releases = ["0.3.0"]'))
        self.commit()
        self.refuses("acorn: 0.3.0 is in known_lost_releases, but was never published")

    def test_configuration_against_a_published_record(self):
        self.with_published()
        file = self.root / "libraries.toml"
        file.write_text(file.read_text().replace('"org/framefork/acorn" = "The code."', ""))
        self.commit()
        self.refuses("0.2.0.json': org/framefork/acorn/0.2.0/.* acorn may not publish there")

    def test_main_went_on(self):
        """Only what the merge changes counts, not what main got in the meantime."""
        self.add_release(OLD_VERSION)
        self.new_release("acorn", VERSION)
        self.git("switch", "--quiet", "main")
        (self.root / "README.md").write_text("new on main\n")
        self.commit()
        self.git("switch", "--quiet", f"publish/acorn-{VERSION}")
        self.assertEqual(self.check(), [PATH])


if __name__ == "__main__":
    unittest.main()
