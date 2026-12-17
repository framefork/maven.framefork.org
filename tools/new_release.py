"""Makes the pull request that publishes releases: new_release.py [--open] LIBRARY VERSION...

Checks each release on GitHub completely, writes the records and commits them on a new branch. Then it prints the commands that push the branch and open
the pull request. With --open it runs them. Merging the pull request publishes the versions for good."""
import argparse
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import configuration
import records
from git import git
from refused import Refused


def prepare(library_name, versions, root="."):
    """Commits the records on a new branch. Returns the commands that are left. Changes nothing if a version is refused."""
    if git("status", "--porcelain", root=root):
        raise Refused("there are uncommitted changes")
    # Full names, here and in the push: if a tag has the same name as a branch, Git takes the tag.
    git("fetch", "--quiet", "origin", "refs/heads/main", root=root)
    base = git("rev-parse", "FETCH_HEAD", root=root).strip()
    if git("rev-parse", "HEAD^{tree}", root=root) != git("rev-parse", f"{base}^{{tree}}", root=root):
        raise Refused("this checkout is not at the newest main of origin, so its checks and records can be old: git switch main && git pull")
    settings = configuration.load(root)
    library = settings.library(library_name)
    if len(set(versions)) < len(versions):
        raise Refused("a version is there twice")
    for version in versions:
        settings.check_version(version)
        if (Path(root) / records.path_of(library.name, version)).exists():
            raise Refused(f"{library.name} {version} has a record already")
    branch = branch_of(library, versions)
    if git("branch", "--list", branch, root=root):
        raise Refused(f"the branch {branch} exists already, from an earlier run. If nobody needs it: git branch -D {branch}")
    texts = {}
    for version in versions:
        texts[records.path_of(library.name, version)] = records.derive(settings, library, version)
        print(f"{library.name} {version}: checked", flush=True)

    title, body = pull_request(library, versions)
    commit(branch, base, texts, title, root)
    return [
        ["git", "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}"],
        ["gh", "pr", "create", "--base", "main", "--head", branch, "--title", title, "--body", body],
    ]


def branch_of(library, versions):
    return f"publish/{library.name}-{versions[0]}" + (f"-and-{len(versions) - 1}-more" if len(versions) > 1 else "")


def pull_request(library, versions):
    """(title, text)"""
    what = f"{library.name} {', '.join(versions)}"
    return f"Publish {what}", f"Merging this pull request publishes {what} on https://maven.framefork.org for good. A published version cannot be changed or removed."


def commit(branch, base, texts, message, root):
    """Commits the files on a new branch, in a worktree of its own. So nothing can happen to the checkout of the maintainer, who may have gone on working there
    during the checks. If the commit fails, for example because the key for signing is missing, the branch disappears again."""
    with tempfile.TemporaryDirectory() as directory:
        worktree = f"{directory}/worktree"
        git("worktree", "add", "--quiet", "--no-track", "-b", branch, worktree, base, root=root)
        committed = False
        try:
            for path, text in texts.items():
                (Path(worktree) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(worktree) / path).write_text(text)
            git("add", "--", *texts, root=worktree)
            git("commit", "--quiet", "--message", message, root=worktree)
            committed = True
        except KeyboardInterrupt:
            raise Refused("interrupted. Nothing was changed")
        except (Refused, OSError) as e:
            raise Refused(f"{e}. Nothing was changed")
        finally:
            git("worktree", "remove", "--force", worktree, root=root)
            if not committed:
                git("branch", "--quiet", "--delete", "--force", branch, root=root)


def main(arguments, root="."):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--open", action="store_true", help="push the branch and open the pull request")
    parser.add_argument("library", metavar="LIBRARY", help="the name in libraries.toml")
    parser.add_argument("versions", metavar="VERSION", nargs="+", help="without the v of the tag")
    options = parser.parse_args(arguments)
    commands = prepare(options.library, options.versions, root)
    if not options.open:
        print("The records are committed on a new branch. Your checkout is as it was. Next:")
    for command in commands:
        print(shlex.join(command), flush=True)
        if options.open and subprocess.run(command, cwd=root).returncode:
            raise Refused("this command failed. The branch with the records is there, so run it again, and the ones after it")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Refused as e:
        sys.exit(f"error: {e}")
