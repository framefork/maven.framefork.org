"""Reads libraries.toml and refuses a configuration that would weaken the checks."""
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from refused import Refused, quoted

# [0-9] and not \d, which also matches the digits of other scripts. No leading zeros, because Maven takes 0.08 and 0.8 for the same version.
NUMBER = "(?:0|[1-9][0-9]*)"
VERSION = re.compile(rf"{NUMBER}(?:\.{NUMBER}){{1,3}}(?:-(?:alpha|beta|milestone|rc)-?{NUMBER})?")
# A name in an artifact directory does not start with a digit, so no artifact can lie inside a version directory of another one.
ARTIFACT = re.compile(r"[a-z][A-Za-z0-9._-]*(?:/[A-Za-z](?:[A-Za-z0-9._-]*[A-Za-z0-9])?){2,}")


@dataclass(frozen=True, kw_only=True)
class Library:
    title: str
    summary: str
    settings_plugin: str
    repository: str
    repository_id: int
    default_branch: str
    known_lost_releases: list[str] = field(default_factory=list)  # versions
    signing_key: str
    artifacts: dict[str, str]  # directory: description
    maven_central_versions: list[str]
    withdrawn: dict[str, str] = field(default_factory=dict)  # version: reason

    @property
    def name(self):
        """Always the name of the repository on GitHub. It is also the directory of the records and of the page."""
        return self.repository.partition("/")[2]

    @property
    def settings_artifact(self):
        """What Gradle asks for when a build applies the settings plugin."""
        return f"{self.settings_plugin.replace('.', '/')}/{self.settings_plugin}.gradle.plugin"


@dataclass(frozen=True)
class Configuration:
    signer_workflow: str
    lock_digits: list[str]
    libraries: list[Library]
    keys: Path

    def library(self, name):
        for library in self.libraries:
            if library.name == name:
                return library
        raise Refused(f"{quoted(name)} is not a library in libraries.toml")

    def check_version(self, version):
        if not VERSION.fullmatch(version):
            raise Refused(f"version {quoted(version)}: expected a version like 1.2, 1.2.3 or 1.2.3.4, optionally with -alpha-1, -beta-1, -milestone-1 or -rc-1")
        if version[0] not in self.lock_digits:
            raise Refused(f"version {version}: the bucket has no lock rules for versions that start with {version[0]}. Add them, then add the digit to lock_digits in libraries.toml")


def version_key(version):
    """Sorts versions like Maven does (ComparableVersion). That few lines are enough for it is because VERSION allows so little."""
    numbers, _, qualifier = version.partition("-")
    numbers = [int(number) for number in numbers.split(".")]
    while numbers and not numbers[-1]:  # for Maven, 1.0 and 1.0.0 are the same
        numbers.pop()
    kind, number = re.fullmatch("([a-z]*)-?([0-9]*)", qualifier).groups()
    return numbers, ["alpha", "beta", "milestone", "rc", ""].index(kind), int(number or 0), version


def load(root):
    """The configuration in the checkout of this repository at root."""
    try:
        raw = tomllib.loads((Path(root) / "libraries.toml").read_text(encoding="utf-8"))
        libraries = [Library(**entry) for entry in raw.pop("library")]
        configuration = Configuration(**raw, libraries=libraries, keys=Path(root) / "keys")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, TypeError, KeyError) as e:
        raise Refused(f"libraries.toml: {quoted(e)}")
    for table in (configuration, *libraries):
        check_types(table)
    if not configuration.lock_digits or not all(re.fullmatch("[0-9]", digit) for digit in configuration.lock_digits):
        raise Refused("libraries.toml: lock_digits has to be a list of single digits")
    if not re.fullmatch(r"framefork/[A-Za-z0-9._-]+/\.github/workflows/[A-Za-z0-9._-]+\.yml", configuration.signer_workflow):
        raise Refused("libraries.toml: signer_workflow has to be a workflow file of a framefork repository")
    for library in libraries:
        check_library(library, configuration)
    for what, values in {
        "repository": [library.repository.lower() for library in libraries],  # GitHub does not distinguish them
        "repository_id": [str(library.repository_id) for library in libraries],
        "artifact": [artifact.lower() for library in libraries for artifact in library.artifacts],  # macOS and Windows do not distinguish them
    }.items():
        if twice := {value for value in values if values.count(value) > 1}:
            raise Refused(f"libraries.toml: {what} {min(twice)} is there twice, upper and lower case aside. Two releases could publish the same files")
    # The page of a library must not lie inside the Maven repository, or hide a part of it.
    if taken := {library.name for library in libraries} & {artifact.split("/")[0].lower() for library in libraries for artifact in library.artifacts}:
        raise Refused(f"libraries.toml: name {min(taken)} is also the first directory of an artifact")
    return configuration


def check_types(table):
    for column in fields(table):
        value = getattr(table, column.name)
        if column.type in (str, int) and type(value) is not column.type:
            raise Refused(f"libraries.toml: {column.name} has to be {'a text' if column.type is str else 'a whole number'}, not {quoted(value)}")
        if column.type == list[str] and (type(value) is not list or any(type(item) is not str for item in value)):
            raise Refused(f"libraries.toml: {column.name} has to be a list of texts, not {quoted(value)}")
        if column.type == dict[str, str] and (type(value) is not dict or any(type(item) is not str for item in value.values())):
            raise Refused(f"libraries.toml: {column.name} has to be a table of texts, not {quoted(value)}")


def check_library(library, configuration):
    for what, value, pattern in [
        ("repository", library.repository, "framefork/[a-z][a-z0-9-]*"),  # the name is a directory, so it has no capitals and no dots
        ("default_branch", library.default_branch, "[A-Za-z0-9][A-Za-z0-9._/-]*"),
        ("signing_key", library.signing_key, "[0-9A-F]{40}"),
        *(("artifact", artifact, ARTIFACT) for artifact in library.artifacts),
    ]:
        if not re.fullmatch(pattern, value):
            raise Refused(f"libraries.toml: {quoted(library.name)}: {what} {quoted(value)} is not valid")
    if not library.artifacts:
        raise Refused(f"libraries.toml: {library.name}: no artifacts")
    if not all(text.strip() for text in (library.title, library.summary, *library.artifacts.values(), *library.withdrawn.values())):
        raise Refused(f"libraries.toml: {library.name}: the title, the summary, a description or a reason is empty")
    if library.settings_artifact not in library.artifacts:
        raise Refused(f"libraries.toml: {library.name}: settings_plugin {quoted(library.settings_plugin)} is not one of its artifacts")
    if library.repository_id < 1:
        raise Refused(f"libraries.toml: {library.name}: repository_id is not valid. `gh api repos/{library.repository} --jq .id` prints it")
    for version in (*library.maven_central_versions, *library.withdrawn, *library.known_lost_releases):
        configuration.check_version(version)
