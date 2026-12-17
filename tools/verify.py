"""Looks at https://maven.framefork.org like everybody does, without any key: verify.py NEW BROKEN, two JSON lists of "<library> <version>" from prepare.py.

Compares with the records: every file of the new versions and of the newest version of each library, and each maven-metadata.xml, page and icon. A file that does
not exist has to be a 404, and maven-metadata.xml must not be kept by a cache."""
import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import configuration
import pages
import records
import web
from configuration import version_key
from prepare import describe
from refused import Refused, quoted

PUBLIC = "https://maven.framefork.org"


def expected_files(settings, known, new, broken):
    """{path: {"size": ..., "md5": ...}}"""
    name = lambda record: f"{record['library']} {record['version']}"
    complete = [record for record in known if name(record) not in broken]
    expected = {path: describe(content) for path, content in pages.build(settings, complete).items()}
    expected |= {path.removesuffix("index.html"): file for path, file in expected.items() if path.endswith("index.html")}  # the address that people use
    for library in settings.libraries:
        mine = sorted((record for record in complete if record["library"] == library.name), key=lambda record: version_key(record["version"]))
        for record in mine:
            if record is mine[-1] or name(record) in new:
                expected |= record["files"]
    return expected


def problem_with(path, file):
    content = web.get(f"{PUBLIC}/{path}", file["size"])
    if content is None:
        return f"{PUBLIC}/{path} does not exist"
    if describe(content) != file:
        return f"{PUBLIC}/{path} has other bytes than expected"
    return None


def cache_problem(path):
    with urllib.request.urlopen(f"{PUBLIC}/{path}", timeout=60) as response:
        header = response.headers.get("Cache-Control") or ""
    return None if "no-cache" in header else f"{PUBLIC}/{path} has the header Cache-Control: {quoted(header)}, so a new version can stay hidden"


def main(new, broken, root="."):
    settings = configuration.load(root)
    expected = expected_files(settings, records.load_all(root, settings), json.loads(new), json.loads(broken))
    with ThreadPoolExecutor(8) as pool:
        problems = [problem for problem in pool.map(lambda item: problem_with(*item), expected.items()) if problem]
    for path in ("org/framefork/no-such-artifact/maven-metadata.xml", *(f"{artifact}/0.0.0/missing.jar" for library in settings.libraries for artifact in library.artifacts)):
        if web.get(f"{PUBLIC}/{path}", 0) is not None:
            problems.append(f"{PUBLIC}/{path} has to be a 404")
    if not problems:
        problems = [problem for path in expected if path.endswith("/maven-metadata.xml") and (problem := cache_problem(path))]
    for problem in problems:
        print(f"::error::{problem}")
    print(f"{len(expected)} addresses checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except Refused as e:
        sys.exit(f"::error::{e}")
