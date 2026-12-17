"""A GitHub, a Maven Central and a maven.framefork.org on this machine. gh is a script in PATH that answers from a file, and the downloads come from a
local server. Everything works as in reality, except that GitHub's lists have two entries on a page."""
import functools
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import support
import github
import origin
import status
import web
from support import ARTIFACT, MARKER, OLD_VERSION, VERSION

COMMIT = "c" * 40
GH = r'''#!{python} -IS
import hashlib, json, sys
root, arguments = "{root}", sys.argv[1:]
with open(root + "/calls", "a") as calls:
    calls.write(json.dumps(arguments) + "\n")
state = json.load(open(root + "/state.json"))
if arguments[:2] == ["attestation", "verify"]:
    found = state["attestations"].get(hashlib.sha256(open(arguments[2], "rb").read()).hexdigest())
    if not found:
        sys.exit("HTTP 404: Not Found")
    print(json.dumps(found))
elif arguments[:3] == ["api", "--hostname", "github.com"]:
    path = arguments[-1]
    if state["failures"]:
        failure = state["failures"].pop(0)
        json.dump(state, open(root + "/state.json", "w"))
        print(failure["output"])
        if failure["error"]:
            sys.exit(failure["error"])
    elif (path := path[:-len("?per_page=100")] if path[1:].endswith("per_page=100") else path) not in state["api"]:
        if "/commits/" in path:
            sys.exit("gh: No commit found for SHA: " + path.split("/commits/")[1] + " (HTTP 422)")
        print('{{"message":"Not Found","status":"404"}}')
        sys.exit("gh: Not Found (HTTP 404)")
    else:
        answer = state["api"][path]
        if isinstance(answer, list):
            if arguments[3:5] != ["--paginate", "--slurp"] or not arguments[-1].endswith("per_page=100"):
                sys.exit("a list without all of its pages")
            answer = [answer[i:i + 2] for i in range(0, len(answer), 2)] or [[]]
        print(json.dumps(answer))
elif arguments[:2] == ["pr", "create"]:
    if failure := state.get("pull request"):
        sys.exit("no pull request\n" if isinstance(failure, int) else failure)
    print("https://github.com/framefork/maven.framefork.org/pull/9")
else:
    sys.exit("unexpected: " + repr(arguments))
'''
LIBRARY = '''
[[library]]
title = "The {name}"
summary = "Grows."
settings_plugin = "org.framefork.{name}"
repository = "framefork/{name}"
repository_id = {id}
default_branch = "main"
signing_key = "{key}"
maven_central_versions = ["{old}"]
[library.artifacts]
"org/framefork/{name}" = "The code."
"org/framefork/{name}/org.framefork.{name}.gradle.plugin" = "The plugin."
'''


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


class WithGitHub(unittest.TestCase):
    """A checkout of this repository in self.root, with the library acorn, whose releases are in self.state."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.key = support.Key(directory.name, "key")
        cls.addClassCleanup(cls.key.stop_agent)
        cls.files = {VERSION: cls.key.sign(support.with_checksums(support.released_files())),
                     OLD_VERSION: cls.key.sign_like_jreleaser(support.with_checksums(support.released_files(OLD_VERSION)))}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.outside = Path(directory.name)
        self.root, self.served, programs = self.outside / "checkout", self.outside / "served", self.outside / "bin"
        for path in (self.root / "keys", self.served / "central", self.served / "public", programs):
            path.mkdir(parents=True)
        (programs / "gh").write_text(GH.format(python=sys.executable, root=self.outside))
        (programs / "gh").chmod(0o755)
        (self.root / "keys" / f"{self.key.fingerprint}.asc").write_bytes(self.key.public())
        self.configure("acorn")
        self.state = {"api": {}, "attestations": {}, "failures": []}
        self.add_repository("acorn", 7)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=self.served))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        address = f"http://127.0.0.1:{server.server_port}"
        for module, name, value in [(github, "SERVER", address), (origin, "MAVEN_CENTRAL", f"{address}/central"), (status, "PUBLIC", f"{address}/public"),
                                    (web, "RETRY_SECONDS", 0), (github, "RETRY_SECONDS", 0)]:
            self.patch(mock.patch.object(module, name, value))
        self.patch(mock.patch.dict(os.environ, {"PATH": f"{programs}:{os.environ['PATH']}"}))

    def patch(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def configure(self, *names):
        head = f'signer_workflow = "{support.SIGNER}"\nlock_digits = ["0"]\n'
        tables = [LIBRARY.format(name=name, id=7 + i, key=self.key.fingerprint, old=OLD_VERSION) for i, name in enumerate(names)]
        (self.root / "libraries.toml").write_text(head + "".join(tables))

    def add_repository(self, name, number):
        repository = f"repos/framefork/{name}"
        self.state["api"] |= {repository: {"id": number}, f"{repository}/releases": [], f"{repository}/tags": []}
        self.save()

    def save(self):
        (self.outside / "state.json").write_text(json.dumps(self.state))

    def add_release(self, version=VERSION, files=None, commit=COMMIT, zip_file=None):
        """Releases the files of the version, with an attestation, and, for the old version, with the same files on Maven Central."""
        files = files or self.files[version]
        data = zip_file or support.zip_of(files)
        tag, sha256, api = f"v{version}", hashlib.sha256(data).hexdigest(), self.state["api"]
        release = {"id": 5, "tag_name": tag, "draft": False, "immutable": True, "published_at": "2026-12-20T10:11:12Z", "assets": [
            {"name": "notes.txt", "state": "uploaded", "size": 1, "digest": "sha256:" + "0" * 64},
            {"name": "maven-repository.zip", "state": "uploaded", "size": len(data), "digest": f"sha256:{sha256}"}]}
        repository = "repos/framefork/acorn"
        api[f"{repository}/releases/tags/{tag}"] = release
        api[f"{repository}/releases"].insert(0, release)
        api[f"{repository}/tags"].insert(0, {"name": tag, "commit": {"sha": commit}})
        api[f"{repository}/commits/tags/{tag}"] = {"sha": commit}
        api[f"{repository}/commits/{tag}"] = {"sha": "b" * 40}  # a branch with the same name
        self.write(f"framefork/acorn/releases/download/{tag}/maven-repository.zip", data)
        if version == OLD_VERSION:
            for path, content in files.items():
                self.write(f"central/{path}", content)
        else:
            self.state["attestations"][sha256] = [support.attestation(commit=commit)]
        self.save()
        return release

    def publish(self, version=VERSION):
        """Puts the files of the version where the Maven repository has them."""
        for path, content in self.files[version].items():
            self.write(f"public/{path}", content)

    def write(self, path, data):
        (self.served / path).parent.mkdir(parents=True, exist_ok=True)
        (self.served / path).write_bytes(data)

    def calls(self):
        return [json.loads(line) for line in (self.outside / "calls").read_text().splitlines()]


assert ARTIFACT == "org/framefork/acorn" and MARKER == "org/framefork/acorn/org.framefork.acorn.gradle.plugin"
