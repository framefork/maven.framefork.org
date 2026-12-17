"""Everything that uses the key of the bucket: bucket.py list FILE writes the listing, bucket.py upload DIRECTORY carries out the plan of prepare.py.

It reads no file that comes from a library, and it never deletes anything. The only program it starts is the AWS CLI of the runner.

Environment: R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY."""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from refused import Refused, quoted

NAMES = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
LOCKED = "ObjectLockedByBucketPolicy"
PARALLEL = 8


class Bucket:
    def __init__(self, environment, directory):
        if missing := [name for name in NAMES if not environment.get(name)]:
            raise Refused(f"{', '.join(missing)} is missing or empty")
        self.endpoint, self.name, key, secret = (environment[name] for name in NAMES)
        # GitHub hides only the exact text of a secret. The address has the account id in it, which can also appear alone or behind the name of the bucket.
        try:
            address = urlsplit(self.endpoint)
            host = address.hostname if address.scheme in ("http", "https") else None
        except ValueError:
            host = None
        if not host:
            raise Refused("R2_ENDPOINT is not an address like https://<account id>.r2.cloudflarestorage.com")
        self.secrets = sorted({text for text in (self.endpoint, host, host.split(".")[0], key, secret) if text}, key=len, reverse=True)
        config = Path(directory) / "aws-config"
        config.write_text("[default]\ns3 =\n  addressing_style = path\n")
        self.environment = {name: environment[name] for name in ("PATH", "HOME", "LANG") if name in environment} | {
            "AWS_ACCESS_KEY_ID": key, "AWS_SECRET_ACCESS_KEY": secret, "AWS_DEFAULT_REGION": "auto", "AWS_CONFIG_FILE": str(config),
            "AWS_EC2_METADATA_DISABLED": "true", "AWS_PAGER": "", "AWS_RETRY_MODE": "standard", "AWS_MAX_ATTEMPTS": "5",
            "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required", "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_required",
        }

    def call(self, *arguments):
        """(answer, None) or (None, error)."""
        result = subprocess.run(["aws", "s3api", *arguments, "--bucket", self.name, "--endpoint-url", self.endpoint, "--output", "json"], env=self.environment, capture_output=True, text=True)
        if result.returncode:
            error = " ".join(result.stderr.split())
            for text in self.secrets:
                error = error.replace(text, "***")
            return None, error or "the AWS CLI failed without a message"
        try:
            return json.loads(result.stdout or "{}"), None
        except ValueError:
            return None, "the AWS CLI did not give JSON"

    def list(self):
        """{path: {"size": ..., "md5": ...}}. The ETag of a file that was uploaded in one piece is its MD5.

        Fetches the pages itself. If the AWS CLI does that, a web page or an empty answer looks exactly like an empty bucket."""
        files, token, seen = {}, None, set()
        while True:
            # As JSON, because the AWS CLI takes an argument that starts with file:// for the name of a file, and would send its content to the server.
            more = ["--cli-input-json", json.dumps({"ContinuationToken": token})] if token else []
            answer, error = self.call("list-objects-v2", "--no-paginate", *more)
            if error:
                raise Refused(f"cannot list the bucket: {quoted(error)}")
            # Every real listing says whether it is complete.
            if not isinstance(answer, dict) or type(answer.get("IsTruncated")) is not bool or answer.get("Name", self.name) != self.name:
                raise Refused("cannot list the bucket: the answer is not a listing of it. Is R2_ENDPOINT the address of the S3 API?")
            try:
                files |= {entry["Key"]: {"size": entry["Size"], "md5": entry["ETag"].strip('"')} for entry in answer.get("Contents") or []}
            except (KeyError, TypeError, AttributeError):
                raise Refused("cannot list the bucket: a file in the listing has no name, size or ETag")
            if not answer["IsTruncated"]:
                return files
            token = answer.get("NextContinuationToken")
            if not token or not isinstance(token, str) or token in seen:
                raise Refused("cannot list the bucket: the listing is not complete, and does not say how to go on")
            seen.add(token)

    def put(self, file, body):
        """The error, or None. Existing version files are never overwritten: the lock rules refuse that, and the condition does it once more. With the MD5, R2
        refuses other bytes than the planned ones before it stores, and so locks, the file."""
        checksum = base64.b64encode(bytes.fromhex(file["md5"])).decode()
        condition = [] if file["replace"] else ["--if-none-match", "*"]
        return self.call("put-object", "--key", file["path"], "--body", str(body), "--content-type", file["content_type"], "--cache-control", file["cache_control"],
                         "--content-md5", checksum, *condition)[1]

    def upload(self, file, directory):
        if error := self.put(file, Path(directory) / file["body"]):
            # If an answer gets lost, the CLI tries again and finds its own upload. Only other bytes are an error.
            answer, _ = self.call("head-object", "--key", file["path"])
            if not answer or {"size": answer.get("ContentLength"), "md5": str(answer.get("ETag")).strip('"')} != {"size": file["size"], "md5": file["md5"]}:
                raise Refused(f"cannot upload {file['path']}: {quoted(error)}")
        print(f"uploaded {file['path']}", flush=True)


def upload(bucket, directory):
    """Uploads one group of files after the other, and compares the bucket with the records afterwards. Returns the problems that are left, and the number of
    lock rules that were tested."""
    plan = json.loads((Path(directory) / "plan.json").read_text())
    if bucket.list() != plan["listing"]:
        raise Refused("the bucket has changed since it was listed. Nothing was uploaded. Run the workflow again")
    for group in plan["groups"]:
        with ThreadPoolExecutor(PARALLEL if group["parallel"] else 1) as pool:
            jobs = [pool.submit(bucket.upload, file, directory) for file in group["files"]]
            try:
                for job in jobs:
                    job.result()
            except Refused:
                pool.shutdown(cancel_futures=True)
                raise
    after = bucket.list()
    problems = [f"{path}: the bucket does not have it as it should be after the upload" for path, file in plan["expected"].items() if after.get(path) != file]
    locked = [path for path in plan["locked"] if path in after]
    return problems + [problem for path in locked if (problem := lock_problem(bucket, path, directory))], len(locked)


def lock_problem(bucket, path, directory):
    """Tries to write a file that is there. A lock rule answers first and refuses it, and without a lock rule the condition does. So nothing can change."""
    body, content = Path(directory) / "lock-test", b"lock test"
    body.write_bytes(content)
    error = bucket.put({"path": path, "replace": False, "content_type": "text/plain", "cache_control": "no-store", "md5": hashlib.md5(content).hexdigest()}, body) or "the file was overwritten"
    return None if LOCKED in error else f"{path}: no lock rule protects it. The answer was {quoted(error)}. Run tools/cloudflare_settings.py"


def main(command, argument):
    with tempfile.TemporaryDirectory() as directory:
        bucket = Bucket(os.environ, directory)
        if command == "list":
            listing = bucket.list()
            Path(argument).write_text(json.dumps(listing, indent=1))
            print(f"{len(listing)} files in the bucket")
        elif command == "upload":
            problems, tested = upload(bucket, argument)
            if problems:
                sys.exit("\n".join(f"::error::{problem}" for problem in problems))
            print(f"The bucket is as it should be. {tested} lock rules were tested, and hold" if tested else
                  "The bucket is as it should be. No lock rule was tested, because there is no file of a version yet")
        else:
            raise Refused("the command is list or upload")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Refused as e:
        sys.exit(f"::error::{e}")
