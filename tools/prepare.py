"""Decides what the bucket needs: prepare.py LISTING DIRECTORY. Reads the zips of the releases and has no key.

LISTING comes from bucket.py. DIRECTORY gets the files to upload and plan.json. A zip is downloaded only if a file of its version is missing in the bucket.

- If the bucket has a file that no record knows, or one with other bytes, there is no plan. Then somebody else has written to the bucket.
- If a release is broken, the others are still published, and the pages and maven-metadata.xml do not mention it. The exit code is 1 all the same.

Writes to GITHUB_OUTPUT: planned=true if there is a plan, and new and broken, two JSON lists of "<library> <version>"."""
import hashlib
import json
import os
import sys
from pathlib import Path

import configuration
import github
import pages
import records
import release
from refused import Refused, quoted

FOREVER = "public, max-age=31536000, immutable, no-transform"
DAY = "public, max-age=86400, no-transform"  # for the icons. They can change, but a browser need not ask for them on every visit
CONTENT_TYPES = {".jar": "application/java-archive", ".pom": "application/xml", ".module": "application/json", ".xml": "application/xml", ".html": "text/html; charset=utf-8",
                 ".ico": "image/x-icon", ".png": "image/png", ".asc": "text/plain", ".md5": "text/plain", ".sha1": "text/plain"}


def describe(content):
    return {"size": len(content), "md5": hashlib.md5(content).hexdigest()}


def check_listing(listing, recorded, derived):
    problems = [f"{quoted(path)} is in the bucket, but in no record" for path in sorted(listing.keys() - recorded.keys() - derived)]
    problems += [f"{path} has other bytes in the bucket than in the record" for path in sorted(recorded.keys() & listing.keys()) if listing[path] != recorded[path]]
    if problems:
        raise Refused(f"nothing is uploaded, because somebody else has written to the bucket. {len(problems)} files, for example: {'; '.join(problems[:5])}")


def read_release(settings, record):
    """All files of a release. The zip has to be the recorded one, and then it goes through the complete check again."""
    library = settings.library(record["library"])
    data = github.download_zip(library, record["tag"], record["zip"]["size"])
    if (found := hashlib.sha256(data).hexdigest()) != record["zip"]["sha256"]:
        raise Refused(f"the zip on GitHub has the SHA-256 {found}, the record has {record['zip']['sha256']}")
    files = release.check(settings, library, record["version"], record["commit"], data, recorded=True)
    if {path: describe(content) for path, content in files.items()} != record["files"]:
        raise Refused("the files in the zip are not the recorded ones")
    return files


def group_of(path):
    """Files first, then the POMs, which make a version visible, and last the POMs of the plugin ids, which point to the other POMs."""
    return 0 if not path.endswith(".pom") else 2 if ".gradle.plugin-" in path else 1


def prepare(settings, known, listing):
    """(plan, {path: content} to upload, broken releases with the reason)."""
    recorded = {path: file for record in known for path, file in record["files"].items()}
    check_listing(listing, recorded, pages.build(settings, known).keys())
    uploads, broken = {}, {}
    for record in sorted(known, key=lambda record: record["published_at"]):
        missing = record["files"].keys() - listing.keys()
        try:
            uploads |= {path: content for path, content in read_release(settings, record).items() if path in missing} if missing else {}
        except Refused as e:
            broken[f"{record['library']} {record['version']}"] = str(e)
    complete = [record for record in known if f"{record['library']} {record['version']}" not in broken]
    derived = pages.build(settings, complete)
    changed = {path: content for path, content in derived.items() if listing.get(path) != describe(content)}

    def file(path, content, number):
        forever = path in recorded
        cache = FOREVER if forever else DAY if path in pages.ICON_NAMES else "public, max-age=300, no-transform" if path.endswith(".html") else "no-cache, no-transform"
        return {"path": path, "body": str(number), "replace": not forever, "content_type": CONTENT_TYPES["." + path.rpartition(".")[2]], "cache_control": cache, **describe(content)}

    everything = uploads | changed
    files = [file(path, content, number) for number, (path, content) in enumerate(everything.items())]
    groups = [{"parallel": True, "files": [file for file in files if file["path"] in uploads and group_of(file["path"]) == number]} for number in range(3)]
    # One after the other and in this order: each maven-metadata.xml with its .sha1 right behind it, then the icons, then the pages, the root page last.
    last = sorted((file for file in files if file["path"] in changed), key=lambda file: (file["path"].endswith(".html"), "/" not in file["path"], file["path"]))
    groups.append({"parallel": False, "files": last})
    expected = {path: file for record in complete for path, file in record["files"].items()} | {path: describe(content) for path, content in derived.items()}
    plan = {"listing": listing, "groups": groups, "expected": expected, "locked": locked(settings, recorded.keys() & (listing.keys() | uploads.keys()))}
    return plan, everything, broken


def locked(settings, paths):
    """One file for each lock rule that has any."""
    prefixes = [f"{artifact}/{digit}" for library in settings.libraries for artifact in library.artifacts for digit in settings.lock_digits]
    return [min(having) for prefix in prefixes if (having := [path for path in paths if path.startswith(prefix)])]


def main(listing, directory, root="."):
    settings = configuration.load(root)
    known = records.load_all(root, settings)
    listing = json.loads(Path(listing).read_text())
    plan, everything, broken = prepare(settings, known, listing)
    directory = Path(directory)
    directory.mkdir(parents=True)
    for number, content in enumerate(everything.values()):
        (directory / str(number)).write_bytes(content)
    (directory / "plan.json").write_text(json.dumps(plan))
    new = [f"{record['library']} {record['version']}" for record in known if record["files"].keys() - listing.keys()]
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"planned=true\nnew={json.dumps([name for name in new if name not in broken])}\nbroken={json.dumps(list(broken))}\n")
    for group in plan["groups"]:
        for file in group["files"]:
            print(f"{'replace' if file['path'] in listing else 'new'} {file['path']}")
    print(f"{len(everything)} files to upload")
    for name, reason in broken.items():
        print(f"::error::{name} is not published: {reason}")
    return 1 if broken else 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except Refused as e:
        sys.exit(f"::error::{e}")
