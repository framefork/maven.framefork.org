"""TEMPORARY, for one pull request only: the library gradle-plugins gets the name of its repository, framefork-gradle-plugins. Remove this file, its test and its two
uses in check_pull_request.py right after that pull request is merged.

Records never change otherwise. Here exactly these ten move to the new directory, and only the line with the name of the library changes in each. Once they have
moved, there is nothing left that this could allow."""
import hashlib

from git import git
from refused import Refused

OLD, NEW = "gradle-plugins", "framefork-gradle-plugins"
VERSIONS = ["0.1.0", "0.2.0", "0.3.0", "0.4.0", "0.5.0", "0.6.0", "0.7.0", "0.7.1", "0.7.2", "0.7.3"]


def is_the_rename(touched, base, root):
    """touched: everything that the pull request changes in releases/, as check_pull_request.changes() gives it."""
    moves = {f"releases/{OLD}/{version}.json": f"releases/{NEW}/{version}.json" for version in VERSIONS}
    if sorted(touched) != sorted([("D", "000000", old) for old in moves] + [("A", "100644", new) for new in moves.values()]):
        return False
    for old, new in moves.items():
        expected = git("show", f"{base}:{old}", root=root).replace(f'  "library": "{OLD}",\n', f'  "library": "{NEW}",\n', 1).encode()
        # Git's own hash of the content, because the text that git() gives has other line ends than the file in some cases.
        if git("rev-parse", f"HEAD:{new}", root=root).strip() != hashlib.sha1(b"blob %d\0" % len(expected) + expected).hexdigest():
            raise Refused(f"{new}: only the name of the library may differ from {old}")
    return True
