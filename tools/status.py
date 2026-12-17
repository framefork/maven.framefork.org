"""Compares the records with the releases on GitHub: status.py. Changes nothing.

Error: a zip was replaced, a tag was moved, a release is not immutable, or a release or its zip is gone. The last one is only a warning if the version is in known_lost_releases in
libraries.toml and the Maven repository has all of its files. Then nothing is broken for anybody, but that is the only copy.
Warning: a release has another date than its record, so it was probably made again. Nobody can correct that."""
import hashlib
import os
import sys

import configuration
import github
import records
import web
from refused import Refused, quoted

PUBLIC = "https://maven.framefork.org"


class Report:
    def __init__(self):
        self.errors, self.lost, self.warnings, self.new = [], [], [], []

    def sections(self):
        """(title, kind of the message, lines), the worst first."""
        return [("Broken", "error", self.errors), ("The Maven repository has the only copy", "warning", self.lost), ("Worth a look", "warning", self.warnings),
                ("Released, but not published", "notice", self.new)]


def compare(settings, root="."):
    report = Report()
    known = records.load_all(root, settings)
    records.check_known_losses(settings, known)
    for library in settings.libraries:
        mine = [record for record in known if record["library"] == library.name]
        try:
            compare_library(library, mine, report)
        except Refused as e:  # one library must not hide the others
            report.errors.append(f"{library.name}: not compared. {e}")
        except (KeyError, TypeError) as e:
            report.errors.append(f"{library.name}: not compared. GitHub gave an answer that this check does not know: {quoted(repr(e))}")
    return report


def compare_library(library, known, report):
    github.check_repository(library)
    releases = {release["tag_name"]: release for release in github.all_pages(f"repos/{library.repository}/releases") if not release["draft"]}
    tags = {tag["name"]: tag["commit"]["sha"] for tag in github.all_pages(f"repos/{library.repository}/tags")}
    for record in known:
        name, tag = f"{library.name} {record['version']}", record["tag"]
        if tags.get(tag, record["commit"]) != record["commit"]:
            report.errors.append(f"{name}: the tag {tag} was moved to {quoted(tags[tag])}. The published files come from {record['commit']}")
        if (zip_on_github := github.zip_of(releases[tag]) if tag in releases else None) is None:
            compare_lost(name, record, "the release has no zip any more" if tag in releases else "the release is gone from GitHub, and its version number is used up",
                         record["version"] in library.known_lost_releases, report)
            continue
        if zip_on_github != record["zip"]:
            report.errors.append(f"{name}: the zip of the release was replaced. The record has the SHA-256 {record['zip']['sha256']}, GitHub has {quoted(zip_on_github['sha256'])}")
        if releases[tag]["published_at"] != record["published_at"]:
            report.warnings.append(f"{name}: the release has the date {quoted(releases[tag]['published_at'])}, the record has {record['published_at']}. Was it made again?")
        if not releases[tag]["immutable"]:
            report.errors.append(f"{name}: the release is not immutable, so its zip can still be replaced or deleted. Switch on immutable releases in {library.repository}, and then "
                                 f"lock this one with an empty update: echo '{{}}' | gh api --method PATCH repos/{library.repository}/releases/{releases[tag]['id']} --input -")
    published = {record["tag"] for record in known}
    for tag, release in releases.items():
        version = tag.removeprefix("v")
        if tag in published or not tag.startswith("v") or not configuration.VERSION.fullmatch(version):
            continue
        if github.zip_of(release):
            report.new.append(f"{library.name} {version}: released, but not published. `tools/new_release.py {library.name} {version}` makes the pull request")
        elif github.unfinished(release):
            report.new.append(f"{library.name} {version}: released, but the upload of {github.ZIP} did not finish, so it cannot be published")
        else:
            report.new.append(f"{library.name} {version}: released without {github.ZIP}, so it cannot be published")


def compare_lost(name, record, what, is_known, report):
    try:
        missing = missing_files(record)
    except Refused as e:  # the other records still have to be looked at
        report.errors.append(f"{name}: {what}, and the Maven repository cannot be read. {e}")
        return
    if missing:
        report.errors.append(f"{name}: {what}. The Maven repository does not have {len(missing)} of its {len(record['files'])} files either, for example {missing[0]}")
    elif is_known:
        report.lost.append(f"{name}: {what}. The Maven repository has the only copy of its files. Never empty the bucket")
    else:
        report.errors.append(f"{name}: {what}. The Maven repository has the only copy of its files. Save them, and then add {record['version']} to known_lost_releases in libraries.toml")


def missing_files(record):
    """The files of a record that the Maven repository does not deliver, or not with the recorded content."""
    def is_there(path, file):
        data = web.get(f"{PUBLIC}/{path}", file["size"])
        return data is not None and hashlib.md5(data).hexdigest() == file["md5"]
    return [path for path, file in record["files"].items() if not is_there(path, file)]


def markdown(report):
    parts = [f"## {title}\n\n" + "\n".join(f"- {line}" for line in lines) for title, _, lines in report.sections() if lines]
    return "\n\n".join(["# Records and releases", *(parts or ["Everything fits."])]) + "\n"


def main(root="."):
    report = compare(configuration.load(root), root)
    for _, kind, lines in report.sections():
        for line in lines:
            print(f"::{kind}::{line}")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as file:
            file.write(markdown(report))
    print(", ".join(f"{title}: {len(lines)}" for title, _, lines in report.sections()))
    return 1 if report.errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refused as e:
        sys.exit(f"::error::{e}")
