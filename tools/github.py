"""Reads releases from GitHub, with the command gh and whatever login it has. Reading public repositories needs no permission."""
import json
import re
import subprocess
import time

import archive
import web
from refused import Refused, quoted

SERVER = "https://github.com"
ZIP = "maven-repository.zip"
RETRY_SECONDS = 5


def api(path, *options, absent=(404,)):
    """GitHub's answer, or None if there is no such thing. absent: the HTTP codes that say so."""
    for attempt in range(1, 5):
        result = subprocess.run(["gh", "api", "--hostname", "github.com", *options, path], capture_output=True, text=True)
        status = re.search(r"\(HTTP ([0-9]{3})\)", result.stderr)
        status = int(status[1]) if status else 0
        if status in absent:
            return None
        problem = " ".join(result.stderr.split())
        if not result.returncode:
            try:
                return json.loads(result.stdout)
            except ValueError:
                problem = "the answer is not JSON"
        if 400 <= status < 500 and status != 429:
            break
        time.sleep(attempt * RETRY_SECONDS)
    raise Refused(f"cannot read {path} from GitHub: {quoted(problem)}. Try again later")


def all_pages(path):
    return [item for page in api(f"{path}?per_page=100", "--paginate", "--slurp") for item in page]


def check_repository(library):
    """A repository that was created again under the same name has another id. A renamed one keeps it."""
    repository = api(f"repos/{library.repository}")
    if repository is None or repository["id"] != library.repository_id:
        raise Refused(f"{library.repository} does not exist, or is not the repository with the id {library.repository_id}")


def unfinished(release):
    """Whether the upload of the zip has begun, but did not finish."""
    return any(asset["name"] == ZIP and asset["state"] != "uploaded" for asset in release["assets"])


def zip_of(release):
    """What GitHub says about the zip of a release: {"size": ..., "sha256": ...}. None if the release has no zip."""
    for asset in release["assets"]:
        if asset["name"] == ZIP and asset["state"] == "uploaded":
            return {"size": asset["size"], "sha256": str(asset["digest"]).removeprefix("sha256:")}
    return None


def commit_of(library, tag):
    """tags/ is needed, because a branch can have the same name. GitHub follows an annotated tag to its commit."""
    commit = api(f"repos/{library.repository}/commits/tags/{tag}", absent=(404, 422))  # 422 is GitHub's answer for a tag that does not exist
    if commit is None:
        raise Refused(f"{library.repository} has no tag {tag}")
    return commit["sha"]


def download_zip(library, tag, size):
    if size > archive.MAX_BYTES:
        raise Refused(f"the zip has {size} bytes, the limit is {archive.MAX_BYTES}")
    data = web.get(f"{SERVER}/{library.repository}/releases/download/{tag}/{ZIP}", size)
    if data is None:
        raise Refused(f"the zip of {library.repository} {tag} cannot be downloaded")
    return data
