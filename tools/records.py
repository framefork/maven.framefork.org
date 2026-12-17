"""The records of the published releases: releases/<library>/<version>.json, one for each. A record is added once and never changes.

The zip stays at the GitHub release. The record has its SHA-256, so that no other zip can take its place, and the size and the MD5 of each file in it,
because that is what the listing of the bucket shows. MD5 is only for that comparison, it protects nothing."""
import hashlib
import json
import re
from pathlib import Path

import archive
import content
import github
import release
from refused import Refused, quoted

DIRECTORY = "releases"
MAX_BYTES = 1024 * 1024  # a release with the most files that a zip can have needs a quarter of it
COMPANIONS = (".asc", ".md5", ".sha1")


def path_of(library_name, version):
    return f"{DIRECTORY}/{library_name}/{version}.json"


def origin_of(library, version):
    """How the check proved where the files come from."""
    return "maven-central" if version in library.maven_central_versions else "attestation"


def derive(configuration, library, version):
    """The text of the record, made from the release on GitHub. The complete check of the release is part of it."""
    configuration.check_version(version)
    github.check_repository(library)
    tag = f"v{version}"
    found = github.api(f"repos/{library.repository}/releases/tags/{tag}")  # never a draft
    if found is None:
        raise Refused(f"{library.repository} has no published release {tag}")
    try:
        zip_on_github = github.zip_of(found)
        if zip_on_github is None:
            raise Refused(f"the release {tag} of {library.repository} has no {github.ZIP}")
        commit, published_at = github.commit_of(library, tag), found["published_at"]
    except (KeyError, TypeError) as e:
        raise Refused(f"GitHub gave an answer that this check does not know: {quoted(repr(e))}")
    data = github.download_zip(library, tag, zip_on_github["size"])
    downloaded = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if downloaded != zip_on_github:
        raise Refused(f"the downloaded zip of {library.repository} {tag} is {downloaded}, but GitHub says {zip_on_github}. Try again later")
    files = release.check(configuration, library, version, commit, data)
    text = text_of({
        "library": library.name, "version": version, "tag": tag, "commit": commit, "published_at": published_at, "origin": origin_of(library, version),
        "zip": downloaded,
        "files": {path: {"size": len(data), "md5": hashlib.md5(data).hexdigest()} for path, data in files.items()},
    })
    parse(text, configuration, library.name, version)
    return text


def text_of(record):
    """The only form of a record: JSON with a line for each file, so that a pull request stays readable."""
    head = {name: record[name] for name in ("library", "version", "tag", "commit", "published_at", "origin")}
    head["zip"] = {name: record["zip"][name] for name in ("size", "sha256")}
    files = [f'    {json.dumps(path)}: {{"size": {json.dumps(file["size"])}, "md5": {json.dumps(file["md5"])}}}' for path, file in sorted(record["files"].items())]
    return json.dumps(head, indent=2).removesuffix("\n}") + ',\n  "files": {\n' + ",\n".join(files) + "\n  }\n}\n"


def parse(text, configuration, library_name, version):
    """The record as a dictionary. Refuses everything that derive() would not write, as far as that can be seen without GitHub."""
    library = configuration.library(library_name)
    configuration.check_version(version)
    try:
        record = json.loads(text)
        if text_of(record) != text:
            raise Refused("not in the form that new_release.py writes")
        zip_file, files = record["zip"], record["files"]
        expected = {"library": library.name, "version": version, "tag": f"v{version}", "origin": origin_of(library, version)}
        for name, value in expected.items():
            if record[name] != value:
                raise Refused(f"{name} is {quoted(record[name])}, expected {value}")
        for what, value, pattern in [
            ("commit", record["commit"], "[0-9a-f]{40}"),
            ("published_at", record["published_at"], "20[0-9]{2}-[01][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z"),
            ("sha256 of the zip", zip_file["sha256"], "[0-9a-f]{64}"),
            *(("md5 of a file", file["md5"], "[0-9a-f]{32}") for file in files.values()),
        ]:
            if not re.fullmatch(pattern, value):
                raise Refused(f"{what} {quoted(value)} is not valid")
        for file in (zip_file, *files.values()):
            if type(file["size"]) is not int or file["size"] < 1:
                raise Refused(f"the size {quoted(file['size'])} is not valid")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise Refused(f"not a record: {quoted(repr(e))}")
    if not files:
        raise Refused("the record has no files")
    for path in files:
        if not archive.NAME.fullmatch(path):
            raise Refused(f"{quoted(path)} is not a plain relative path")
        real = next((path.removesuffix(suffix) for suffix in COMPANIONS if path.endswith(suffix)), path)
        if not {real, *(real + suffix for suffix in COMPANIONS)} <= files.keys():
            raise Refused(f"{path}: the file itself or one of its .asc, .md5 and .sha1 is missing")
        if not real.endswith((".jar", ".pom", ".module")):
            raise Refused(f"{path}: not a kind of file that is published")
        content.check_path(real, library, version)
    return record


def check_known_losses(configuration, known):
    """Only for the check of a pull request and the status report. A wrong entry must not stop the sync."""
    for library in configuration.libraries:
        if unknown := set(library.known_lost_releases) - {record["version"] for record in known if record["library"] == library.name}:
            raise Refused(f"libraries.toml: {library.name}: {min(unknown)} is in known_lost_releases, but was never published")


def read(root, name, configuration):
    """The record in one file. name: its path from the root of the repository."""
    if not (match := re.fullmatch(rf"{DIRECTORY}/([^/]+)/([^/]+)\.json", name)):
        raise Refused(f"{quoted(name)}: only {path_of('<library>', '<version>')} belongs there")
    path = Path(root) / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise Refused(f"{quoted(name)}: not a regular file, or too large")
    try:
        return parse(path.read_bytes().decode(), configuration, *match.groups())
    except (Refused, UnicodeDecodeError) as e:
        raise Refused(f"{quoted(name)}: {e if isinstance(e, Refused) else 'not text'}")


def load_all(root, configuration):
    """All records, sorted by path. One that is wrong refuses all, because nothing else says what may be in the bucket."""
    root = Path(root)
    paths = [path for path in (root / DIRECTORY).rglob("*") if path.is_symlink() or not path.is_dir()]
    known = [read(root, path.relative_to(root).as_posix(), configuration) for path in sorted(paths)]
    for library in configuration.libraries:
        published = {record["version"] for record in known if record["library"] == library.name}
        if unknown := library.withdrawn.keys() - published:
            raise Refused(f"libraries.toml: {library.name}: {min(unknown)} is withdrawn, but was never published")
        usable = {path.split("/")[-2] for record in known if record["library"] == library.name for path in record["files"] if path.startswith(library.settings_artifact + "/")}
        if library.withdrawn and not usable - library.withdrawn.keys():
            raise Refused(f"libraries.toml: {library.name}: every version with the settings plugin is withdrawn. One has to stay, so publish a good one first")
    return known
