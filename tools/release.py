"""The complete check of one release. Every other tool takes the files of a release only from here."""
import re

import archive
import content
import origin
import signatures
from refused import Refused, quoted


def check(configuration, library, version, commit, data, recorded=False):
    """data: the zip of the GitHub release. commit: the one that the tag of the release points to. recorded: this zip was accepted before, so that its key was
    good then. Returns {path: content}, or raises Refused."""
    configuration.check_version(version)
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise Refused(f"{quoted(commit)} is not the full hash of a commit")
    files = archive.read(data)
    content.check(files, library, version)
    from_maven_central = version in library.maven_central_versions
    signatures.check(files, library.signing_key, configuration.keys, by_jreleaser=from_maven_central, recorded=recorded)
    if from_maven_central:
        origin.check_maven_central(files, library, version)
    else:
        origin.check_attestation(data, library, configuration.signer_workflow, commit)
    return files
