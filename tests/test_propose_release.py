"""The pull request that the release workflow of a library opens, with a real git remote and the imitated gh."""
import contextlib
import io
import os
import unittest
from unittest import mock

import support  # noqa: F401
import propose_release
import records
from refused import Refused
from support import VERSION
from test_pull_request import PATH, PullRequestTest

BRANCH = f"publish/acorn-{VERSION}"
PULLS = "repos/framefork/maven.framefork.org/pulls?state=all&base=main&head=framefork:publish%2Facorn-0.2.0"


class ProposeReleaseTest(PullRequestTest):
    def setUp(self):
        super().setUp()
        self.pulls()
        self.state["api"]["users/the-app%5Bbot%5D"] = {"id": 5}
        self.save()

    def pulls(self, *states):
        """The pull requests for the branch. GitHub gives the newest first."""
        self.state["api"][PULLS] = [{"number": number, "html_url": f"https://github.com/framefork/maven.framefork.org/pull/{number}", "state": "open" if state == "open" else "closed",
                                     "merged_at": "2026-12-20T10:00:00Z" if state == "merged" else None} for number, state in enumerate(states, 1)]
        self.save()

    def run_step(self, step, repository_id="7", version=VERSION):
        """(output, summary)"""
        summary = self.outside / "summary"
        summary.write_text("")
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary), "APP_SLUG": "the-app"}), contextlib.redirect_stdout(io.StringIO()) as output:
            propose_release.main([step, repository_id, version], self.root)
        return output.getvalue(), summary.read_text()

    def refuses(self, message, step, **more):
        with self.assertRaisesRegex(Refused, message) as refused:
            self.run_step(step, **more)
        self.assertNotIn("\n", str(refused.exception))

    def fresh_checkout(self):
        """What the next run starts with: the newest main, without the branch."""
        self.git("switch", "--quiet", "--discard-changes", "main")
        self.git("clean", "--quiet", "-d", "--force")
        if self.git("branch", "--list", BRANCH):
            self.git("branch", "--quiet", "--delete", "--force", BRANCH)

    def remote(self, branch=BRANCH):
        return self.git("ls-remote", "origin", f"refs/heads/{branch}")[:40]

    def creations(self):
        return [call for call in self.calls() if call[:2] == ["pr", "create"]]

    def test_opens_a_draft(self):
        self.run_step("record")
        self.assertEqual((self.remote(), self.creations()), ("", []), "the first step writes nothing to GitHub")
        output, summary = self.run_step("open")
        self.assertIn("https://github.com/framefork/maven.framefork.org/pull/9", summary)
        self.assertEqual(self.remote(), self.git("rev-parse", BRANCH))
        self.assertEqual(self.git("diff-tree", "-r", "--name-only", "main", BRANCH), PATH)
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>|%cn <%ce>|%s", BRANCH), "|".join(["the-app[bot] <5+the-app[bot]@users.noreply.github.com>"] * 2 + ["Publish acorn 0.2.0"]))
        call, = self.creations()
        self.assertEqual(call[:11], ["pr", "create", "--repo", "framefork/maven.framefork.org", "--draft", "--base", "main", "--head", BRANCH, "--title", "Publish acorn 0.2.0"])

    def test_the_second_step_reads_nothing_of_the_library(self):
        self.run_step("record")
        before = len(self.calls())
        with mock.patch.object(records, "derive", side_effect=AssertionError):
            self.run_step("open")
        self.assertFalse([call for call in self.calls()[before:] if "framefork/acorn" in " ".join(call) or "attestation" in call])

    def test_open_pull_request_is_a_success(self):
        self.run_step("record")
        self.run_step("open")
        head = self.remote()
        self.pulls("open", "closed")
        self.fresh_checkout()
        self.run_step("record")
        output, summary = self.run_step("open")
        self.assertIn("is open already: https://github.com/framefork/maven.framefork.org/pull/1", summary)
        self.assertEqual((self.remote(), len(self.creations())), (head, 1))

    def test_open_pull_request_that_was_brought_up_to_date(self):
        self.run_step("record")
        self.run_step("open")
        self.fresh_checkout()
        (self.root / "README.md").write_text("newer\n")
        self.commit()
        self.git("push", "--quiet", "origin", "main")
        self.pulls("open")
        self.run_step("record")
        self.assertIn("is open already", self.run_step("open")[0], "main went on, and nobody has updated the pull request yet")
        self.git("clean", "--quiet", "-d", "--force")
        self.git("switch", "--quiet", "--create", BRANCH, f"origin/{BRANCH}")
        self.git("merge", "--quiet", "--no-edit", "main")
        self.git("push", "--quiet", "origin", f"refs/heads/{BRANCH}")
        self.pulls("open")
        self.fresh_checkout()
        self.run_step("record")
        self.assertIn("is open already", self.run_step("open")[0])

    def test_open_pull_request_with_something_else(self):
        self.run_step("record")
        self.run_step("open")
        good = (self.root / "README.md").read_text()
        head = self.remote()
        for path, text in {"README.md": "changed\n", PATH: "{}\n"}.items():
            with self.subTest(path):
                self.fresh_checkout()
                self.git("switch", "--quiet", "--force-create", "other", head)
                (self.root / path).write_text(text)
                self.commit()
                self.git("push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{BRANCH}")
                self.git("switch", "--quiet", "main")
                self.run_step("record")
                self.pulls("open")
                self.refuses("the open pull request has something else than the record of this release: https://github.com/framefork/maven.framefork.org/pull/1", "open")
                self.assertEqual((self.root / "README.md").read_text(), good)

    def test_closed_pull_request_is_not_opened_again(self):
        self.run_step("record")
        for states in (["closed"], ["merged", "closed"]):
            self.pulls(*states)
            self.refuses(f"was closed without a merge, so it is not opened again: .*/pull/{len(states)} . .*gh pr reopen {len(states)} --repo framefork/maven.framefork.org$", "open")
        self.assertEqual((self.remote(), self.creations()), ("", []))

    def test_branch_of_a_run_that_stopped(self):
        """It has another commit, so a push has to replace it."""
        (self.root / "README.md").write_text("old\n")
        self.git("switch", "--quiet", "--create", "old")
        self.commit()
        self.git("push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        self.git("switch", "--quiet", "main")
        self.run_step("record")
        self.run_step("open")
        self.assertEqual(self.remote(), self.git("rev-parse", BRANCH))
        self.assertEqual(len(self.creations()), 1)

    def test_record_that_is_on_main(self):
        self.run_step("record")
        self.commit()
        self.git("push", "--quiet", "origin", "main")
        self.assertIn("acorn 0.2.0 has its record already. There is nothing left to do.", self.run_step("record")[1])
        self.assertEqual(self.git("branch", "--list", BRANCH), "")
        self.assertEqual(self.run_step("open"), ("", ""))
        self.assertEqual((self.remote(), self.creations()), ("", []))
        (self.root / PATH).write_text((self.root / PATH).read_text().replace('"size": 7', '"size": 8'))
        self.commit()
        self.refuses("is on main, but the release on GitHub gives another record", "record")

    def test_only_the_own_library(self):
        for step in ("record", "open"):
            for repository_id in ("8", "", "7\n", "acorn"):
                self.refuses("no library in libraries.toml has the repository_id", step, repository_id=repository_id)
            for version in ("../x", "v0.2.0", "$(id)", "0.2.0\n"):
                self.refuses("expected a version like", step, version=version)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            propose_release.main(["record", "7", "--help-me"], self.root)

    def test_release_that_is_refused(self):
        self.state["attestations"].clear()
        self.save()
        self.refuses("no valid attestation", "record")
        self.assertFalse((self.root / PATH).exists())

    def test_app_without_a_user(self):
        self.run_step("record")
        del self.state["api"]["users/the-app%5Bbot%5D"]
        self.save()
        self.refuses(r"GitHub has no user 'the-app\[bot\]'. APP_SLUG has to be the name of the GitHub App", "open")
        self.assertEqual(self.remote(), "")

    def test_failing_commands(self):
        self.run_step("record")
        self.state["pull request"] = "GraphQL: Resource not accessible by integration\n::error::x"
        self.save()
        self.refuses("gh pr failed: 'GraphQL: Resource not accessible by integration ::error::x'", "open")
        self.state["pull request"] = 0
        self.save()
        self.fresh_checkout()
        self.run_step("record")
        self.assertIn("is open", self.run_step("open")[0], "the branch is on GitHub, and the next run replaces it")
        self.fresh_checkout()
        self.run_step("record")
        (self.outside / "origin/hooks").mkdir(exist_ok=True)
        hook = self.outside / "origin/hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho 'protected' >&2\nexit 1\n")
        hook.chmod(0o755)
        self.patch(mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2030-01-01T00:00:00Z"}))  # another commit than the one that is there
        self.refuses("git push failed: .*protected", "open")


del PullRequestTest  # so that unittest does not run it here again


if __name__ == "__main__":
    unittest.main()
