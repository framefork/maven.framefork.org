"""Makes the pull request that publishes a release, as the last job of the library's release workflow. For the maintainer there is new_release.py.

    propose_release.py record REPOSITORY_ID VERSION    checks the release, and writes its record into the checkout
    propose_release.py open REPOSITORY_ID VERSION      commits the record, pushes it on a branch of its own, and opens the pull request as a draft

Two steps, because they need two tokens. The first one reads the zip and needs only the token of the job. The second one gets the token of the GitHub App that
may write to this repository, and reads nothing that comes from the library. It commits as the App, whose name comes in the variable APP_SLUG.

Both can be repeated. A record that is on main already, and an open pull request with the same record, are a success. The id comes from GitHub, so a workflow
cannot name another library than its own."""
import argparse
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import configuration
import github
import records
from git import git
from new_release import branch_of, commit, pull_request
from refused import Refused, quoted

REPOSITORY = "framefork/maven.framefork.org"


def library_with(settings, repository_id):
    for library in settings.libraries:
        if str(library.repository_id) == repository_id:
            return library
    raise Refused(f"no library in libraries.toml has the repository_id {quoted(repository_id)}. Add the library first, as the README says")


def record_on_main(root, path):
    """The text, or None. Not the file in the checkout, because that can be the new record."""
    return git("show", f"HEAD:{path}", root=root) if git("ls-tree", "--name-only", "HEAD", "--", path, root=root) else None


def make_record(settings, library, version, root):
    path = records.path_of(library.name, version)
    text = records.derive(settings, library, version)
    if (present := record_on_main(root, path)) is None:
        (Path(root) / path).parent.mkdir(parents=True, exist_ok=True)
        (Path(root) / path).write_text(text)
        print(f"{library.name} {version}: checked, and the record is written")
    elif present != text:
        raise Refused(f"{path} is on main, but the release on GitHub gives another record. Look at the status report")
    else:
        say(f"{library.name} {version} has its record already. There is nothing left to do.")


def open_pull_request(library, version, root):
    path, branch = records.path_of(library.name, version), branch_of(library, [version])
    if record_on_main(root, path) is not None:
        return
    text = (Path(root) / path).read_text()
    owner = REPOSITORY.partition("/")[0]
    found = github.api(f"repos/{REPOSITORY}/pulls?state=all&base=main&head={owner}:{quote(branch, safe='')}&per_page=100", "--paginate", "--slurp")
    known = [pull for page in found for pull in page]
    if opened := [pull for pull in known if pull["state"] == "open"]:
        check_content(branch, path, text, root, opened[0]["html_url"])
        say(f"The pull request for {library.name} {version} is open already: {opened[0]['html_url']}")
        return
    if closed := [pull for pull in known if not pull["merged_at"]]:
        url, number = closed[0]["html_url"], closed[0]["number"]
        raise Refused(f"the pull request for {library.name} {version} was closed without a merge, so it is not opened again: {url} . If the version shall be published, "
                      f"open it again with: gh pr reopen {number} --repo {REPOSITORY}")
    # There may be a branch without a pull request, from a run that stopped between the two commands.
    title, body = pull_request(library, [version])
    become_the_app()
    commit(branch, git("rev-parse", "HEAD", root=root).strip(), {path: text}, title, root)
    for command in (["git", "push", "--force", "origin", f"refs/heads/{branch}:refs/heads/{branch}"],
                    ["gh", "pr", "create", "--repo", REPOSITORY, "--draft", "--base", "main", "--head", branch, "--title", title, "--body", body]):
        result = subprocess.run(command, cwd=root, capture_output=True, text=True)
        if result.returncode:
            raise Refused(f"{command[0]} {command[1]} failed: {quoted(' '.join(result.stderr.split()))}")
    say(f"The pull request for {library.name} {version} is open: {result.stdout.strip()} . Mark it as ready and merge it to publish the version.")


def check_content(branch, path, text, root, url):
    """Somebody can have pushed something else to the branch of the open pull request."""
    git("fetch", "--quiet", "origin", "refs/heads/main", root=root)
    base = git("rev-parse", "FETCH_HEAD", root=root).strip()
    git("fetch", "--quiet", "origin", f"refs/heads/{branch}", root=root)
    head = git("rev-parse", "FETCH_HEAD", root=root).strip()
    changed = git("diff-tree", "-r", "-z", "--name-only", git("merge-base", base, head, root=root).strip(), head, root=root).split("\0")[:-1]
    if changed != [path] or git("show", f"{head}:{path}", root=root) != text:
        raise Refused(f"the open pull request has something else than the record of this release: {url} . Find out who changed it, and close it")


def become_the_app():
    """Commits get the identity that GitHub gives the App, so that it shows them as the App's."""
    name = f"{os.environ.get('APP_SLUG') or 'missing'}[bot]"
    user = github.api(f"users/{quote(name)}")
    if user is None:
        raise Refused(f"GitHub has no user {quoted(name)}. APP_SLUG has to be the name of the GitHub App")
    for role in ("AUTHOR", "COMMITTER"):
        os.environ[f"GIT_{role}_NAME"], os.environ[f"GIT_{role}_EMAIL"] = name, f"{user['id']}+{name}@users.noreply.github.com"


def say(text):
    """For the log and for the summary of the run."""
    print(text, flush=True)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as file:
            file.write(f"{text}\n")


def main(arguments, root="."):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["record", "open"])
    parser.add_argument("repository_id", metavar="REPOSITORY_ID")
    parser.add_argument("version", metavar="VERSION", help="without the v of the tag")
    options = parser.parse_args(arguments)
    settings = configuration.load(root)
    library = library_with(settings, options.repository_id)
    settings.check_version(options.version)
    if options.step == "record":
        make_record(settings, library, options.version, root)
    else:
        open_pull_request(library, options.version, root)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Refused as e:
        sys.exit(f"::error::{e}")
