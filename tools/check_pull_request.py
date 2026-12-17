"""The check that a pull request needs before it can be merged: check_pull_request.py BASE. BASE: the commit that the checked out one is compared with.

- Records are only added, never changed or removed, and never together with anything else.
- Each new record has to be exactly the one that comes out of the release on GitHub now. What the pull request says is not believed.
- All records have to be valid, so that a change of libraries.toml or of the tools cannot turn against a version that is published."""
import sys
from pathlib import Path

import configuration
import records
import rename_exception  # TEMPORARY
from git import git
from refused import Refused, quoted


def changes(base, root):
    """[(kind of the change, mode of the file, path)] between the base and the checked out commit."""
    fields = git("diff-tree", "-r", "-z", "--raw", "--ignore-submodules=none", base, "HEAD", "--", root=root).split("\0")[:-1]
    return [(meta.split()[4], meta.split()[1], path) for meta, path in zip(fields[::2], fields[1::2])]


def check(base, root="."):
    """The paths of the new records."""
    changed = changes(base, root)
    touched = [change for change in changed if change[2].split("/")[0] == records.DIRECTORY]
    for _, _, path in changed:
        if (top := path.split("/")[0]) != records.DIRECTORY and top.lower() == records.DIRECTORY:
            raise Refused(f"{quoted(path)}: differs from {records.DIRECTORY}/ only in upper and lower case")
    if rename_exception.is_the_rename(touched, base, root):  # TEMPORARY
        changed = touched = [change for change in touched if change[0] == "A"]
    if touched and len(touched) < len(changed):
        raise Refused("this pull request changes records and other files. Make two, so that a change of the tools is never merged with the records they check")
    for kind, mode, path in touched:
        if kind != "A" or mode != "100644":
            raise Refused(f"{quoted(path)}: a record is added once as a regular file, and never changed or removed")
    settings = configuration.load(root)
    records.check_known_losses(settings, records.load_all(root, settings))
    for _, _, path in touched:
        record = records.read(root, path, settings)
        library, version = settings.library(record["library"]), record["version"]
        if records.derive(settings, library, version) != (Path(root) / path).read_text():
            raise Refused(f"{path}: the release on GitHub gives another record. Make it again with new_release.py")
        print(f"{library.name} {version}: the record is right", flush=True)
    return [path for _, _, path in touched]


if __name__ == "__main__":
    try:
        new = check(sys.argv[1])
        print(f"{len(new)} new records. Merging publishes them for good" if new else "No new record")
    except Refused as e:
        sys.exit(f"::error::{e}")
