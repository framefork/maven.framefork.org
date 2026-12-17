"""Checks where a release comes from: from the shared release workflow, or, for a fixed list of old versions, from Maven Central."""
import http.client
import json
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from configuration import VERSION
from refused import Refused, quoted

MAVEN_CENTRAL = "https://repo1.maven.org/maven2"


def check_attestation(data, library, signer_workflow, commit):
    """GitHub has attested that the signer workflow made exactly this zip, on a runner of GitHub, from this commit on the library's default branch.

    The signer workflow itself has to come from the branch main or from a version tag of its repository, not from another branch or a bare commit."""
    with tempfile.NamedTemporaryFile(suffix=".zip") as file:
        file.write(data)
        file.flush()
        result = subprocess.run([
            "gh", "attestation", "verify", file.name, "--format", "json",
            "--repo", library.repository, "--source-ref", f"refs/heads/{library.default_branch}",
            "--signer-workflow", signer_workflow, "--deny-self-hosted-runners",
        ], capture_output=True, text=True)
    if result.returncode:
        raise Refused(f"no valid attestation of {signer_workflow} for {library.repository}: {quoted(' '.join(result.stderr.split()))}")
    # gh compares the name of the repository. Its id also tells a repository apart that was created again under the same name. gh ignores the branch or
    # tag of the signer workflow. A repeated release job can leave several attestations, and one of them has to fit in all points.
    signer = re.compile(re.escape(f"https://github.com/{signer_workflow}@refs/") + f"(heads/main|tags/v{VERSION.pattern})")
    try:
        certificates = [entry["verificationResult"]["signature"]["certificate"] for entry in json.loads(result.stdout)]
        fitting = [c for c in certificates if c["sourceRepositoryIdentifier"] == str(library.repository_id) and c["sourceRepositoryDigest"] == commit]
        signers = [str(c["buildSignerURI"]) for c in fitting]
    except (ValueError, KeyError, TypeError) as e:
        raise Refused(f"gh attestation verify gave an answer that this check does not know: {quoted(repr(e))}")
    if not fitting:
        raise Refused(f"the zip was not built from the commit {commit} of the repository with the id {library.repository_id}")
    if not any(signer.fullmatch(uri) for uri in signers):
        raise Refused(f"the signer workflow was used from {quoted(signers[0])}. Allowed are its branch main and its version tags")


def check_maven_central(files, library, version):
    """Maven Central has exactly these files, checksums and signatures included, and none of the library's artifacts is missing."""
    if version not in library.maven_central_versions:
        raise Refused(f"{library.name} {version} is not in maven_central_versions")
    for path in sorted(files):
        if fetch(path, len(files[path])) != files[path]:
            raise Refused(f"{path}: differs from the file on Maven Central, or is not there")
    for artifact in library.artifacts:
        path = f"{artifact}/{version}/{artifact.rpartition('/')[2]}-{version}.pom"
        if path not in files and fetch(path, 0) is not None:
            raise Refused(f"{path}: is on Maven Central, but not in the zip")


def fetch(path, size):
    """At most one byte more than size, which is enough to see a difference. None if Maven Central does not have the file."""
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(f"{MAVEN_CENTRAL}/{path}", timeout=60) as response:
                content = response.read(size + 1)
                if len(content) > size or not response.length:  # length: what is still missing according to the server
                    return content
                problem = "the answer was cut off"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            problem = f"HTTP {e.code}"
            if e.code != 429 and e.code < 500:
                break
        except (OSError, http.client.HTTPException) as e:
            problem = quoted(e)
        time.sleep(attempt * RETRY_SECONDS)
    raise Refused(f"cannot compare {path} with Maven Central: {problem}. Try again later")


RETRY_SECONDS = 5
