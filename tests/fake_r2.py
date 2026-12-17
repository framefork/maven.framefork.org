"""A bucket on this machine, for the real AWS CLI. It does what real R2 did in our trial on 2026-12-17: a lock rule answers first, with 409, then the condition
If-None-Match, with 412, and the ETag of a file is its MD5, in the listing too. The listing has the fields that Cloudflare documents for R2. Real R2 sends no
Prefix, unlike Amazon. Nobody has tried Content-MD5 on real R2 yet; here it works as documented, and a request without it is refused. The bucket also delivers
the files publicly, under /public, with index.html for an address that ends with a slash."""
import base64
import hashlib
import http.server
import itertools
import json
import threading
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape

KEY, SECRET, BUCKET = "the-key-id", "the-secret-key", "the-bucket"


def quick_call(this, *arguments):
    """Does what Bucket.call() does with the AWS CLI, for the few commands that bucket.py uses, without starting a program for each file."""
    command, rest = arguments[0], [argument for argument in arguments[1:] if argument != "--no-paginate"]
    options = dict(zip(rest[::2], rest[1::2]))
    names = {"--content-type": "Content-Type", "--cache-control": "Cache-Control", "--if-none-match": "If-None-Match", "--content-md5": "Content-MD5"}
    headers = {"Authorization": f"Credential={this.environment['AWS_ACCESS_KEY_ID']}/"} | {names[name]: value for name, value in options.items() if name in names}
    path = quote(f"/{this.name}/{options.get('--key', '')}")
    if command == "head-object":
        try:
            with urlopen(Request(this.endpoint + path, headers=headers, method="HEAD")) as response:
                return {"ETag": response.headers["ETag"], "ContentLength": int(response.headers["Content-Length"])}, None
        except HTTPError as e:
            return None, str(e)
    if command == "put-object":
        try:
            urlopen(Request(this.endpoint + path, Path(options["--body"]).read_bytes(), headers, method="PUT")).close()
            return {}, None
        except HTTPError as e:
            return None, f"An error occurred ({ElementTree.fromstring(e.read()).findtext('Code')}) when calling the PutObject operation"
    assert command == "list-objects-v2" and "--no-paginate" in arguments
    token = json.loads(options.get("--cli-input-json", "{}")).get("ContinuationToken")
    with urlopen(Request(f"{this.endpoint}{path}?list-type=2{f'&continuation-token={token}' if token else ''}", headers=headers)) as response:
        page = ElementTree.fromstring(response.read())
    entries = [{"Key": entry.findtext("Key"), "ETag": entry.findtext("ETag"), "Size": int(entry.findtext("Size"))} for entry in page.findall("Contents")]
    return {"Name": page.findtext("Name"), "IsTruncated": page.findtext("IsTruncated") == "true", "NextContinuationToken": page.findtext("NextContinuationToken"), "Contents": entries}, None


class FakeR2:
    def __init__(self, locks):
        self.files = {}  # path: (content, headers, number of the upload)
        self.locks = locks
        self.requests = []  # (method, path, status)
        self.on_put = lambda path: None  # runs before an upload is answered
        self.lose_answer_of = None
        self.damage = None  # the path of an upload whose last byte gets lost on the way
        self.page_size = 5
        self.tokens = []  # with which the next page of a listing was asked for
        self.listings = []  # bytes for the next answers to a listing. None: the real one
        self.numbers = itertools.count()
        self.lock = threading.Lock()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (Handler,), {"r2": self}))
        self.server.handle_error = lambda *_: None  # a client that was killed
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def contents(self):
        return {path: content for path, (content, _, _) in self.files.items()}

    def uploads(self):
        """The paths in the order in which they were written."""
        return [path for method, path, status in self.requests if method == "PUT" and status == 200]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def answer(self, status, content=b"", headers=None, path=""):
        self.r2.requests.append((self.command, path, status))
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if "Content-Length" not in (headers or {}):
            self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def error(self, status, code, path):
        self.answer(status, f"<?xml version='1.0'?><Error><Code>{code}</Code><Message>no</Message></Error>".encode(), {"Content-Type": "application/xml"}, path)

    def path_in_bucket(self):
        """None, after an answer, if the request does not have the key or is for another bucket."""
        bucket, _, path = unquote(urlsplit(self.path).path)[1:].partition("/")
        if f"Credential={KEY}/" not in self.headers.get("Authorization", ""):
            self.error(403, "InvalidAccessKeyId", path)
        elif bucket != BUCKET:
            self.error(404, "NoSuchBucket", path)
        else:
            return path
        return None

    def do_GET(self):
        if self.path.startswith("/public/"):
            path = self.path.removeprefix("/public/")
            path += "index.html" if path.endswith("/") or not path else ""
            if path not in self.r2.files:
                return self.answer(404, path=path)
            content, headers, _ = self.r2.files[path]
            return self.answer(200, content, headers, path)
        if (path := self.path_in_bucket()) is None:
            return None
        query = parse_qs(urlsplit(self.path).query)
        if path or query.get("list-type") != ["2"]:
            return self.error(400, "Unexpected", path)
        self.r2.tokens += query.get("continuation-token", [])
        if self.r2.listings and (content := self.r2.listings.pop(0)) is not None:
            return self.answer(200, content)
        size, paths = self.r2.page_size, sorted(self.r2.files)
        start = int(query.get("continuation-token", ["0"])[0])
        entries = "".join(f"<Contents><Key>{escape(path)}</Key><ETag>&quot;{hashlib.md5(self.r2.files[path][0]).hexdigest()}&quot;</ETag><Size>{len(self.r2.files[path][0])}</Size></Contents>"
                          for path in paths[start:start + size])
        more = f"<IsTruncated>true</IsTruncated><NextContinuationToken>{start + size}</NextContinuationToken>" if start + size < len(paths) else "<IsTruncated>false</IsTruncated>"
        more = f"<Name>{BUCKET}</Name><MaxKeys>1000</MaxKeys><KeyCount>{len(paths[start:start + size])}</KeyCount>{more}"
        return self.answer(200, f"<?xml version='1.0'?><ListBucketResult>{more}{entries}</ListBucketResult>".encode(), {"Content-Type": "application/xml"})

    def do_HEAD(self):
        if (path := self.path_in_bucket()) is not None:
            if path not in self.r2.files:
                return self.answer(404, path=path)
            content = self.r2.files[path][0]
            self.answer(200, headers={"ETag": f'"{hashlib.md5(content).hexdigest()}"', "Content-Length": str(len(content))}, path=path)

    def do_PUT(self):
        content = self.rfile.read(int(self.headers["Content-Length"]))
        if (path := self.path_in_bucket()) is None:
            return None
        self.r2.on_put(path)
        content = content[:-1] if path == self.r2.damage else content
        if self.headers.get("Content-MD5") != base64.b64encode(hashlib.md5(content).digest()).decode():
            return self.error(400, "BadDigest", path)
        with self.r2.lock:
            if path in self.r2.files and any(path.startswith(prefix) for prefix in self.r2.locks):
                return self.error(409, "ObjectLockedByBucketPolicy", path)
            if path in self.r2.files and self.headers.get("If-None-Match") == "*":
                return self.error(412, "PreconditionFailed", path)
            self.r2.files[path] = (content, {name: self.headers[name] for name in ("Content-Type", "Cache-Control")}, next(self.r2.numbers))
        if path == self.r2.lose_answer_of:
            self.r2.lose_answer_of = None
            return self.error(500, "InternalError", path)
        return self.answer(200, headers={"ETag": f'"{hashlib.md5(content).hexdigest()}"'}, path=path)

    def do_DELETE(self):
        self.error(403, "NobodyMayDelete", self.path)

    do_POST = do_DELETE
