"""Access to the Cloudflare API for the local settings script, limited to one account.

The account id and the token come only from one local file, which is never executed, changed or printed. Nothing else on the machine is asked: no
environment variable, no proxy, no login of another Cloudflare tool."""
import http.client
import json
import os
import re
import stat
import urllib.error
import urllib.request
from pathlib import Path

from refused import Refused

ACCOUNT_FILE = Path.home() / ".config/framefork-maven/cloudflare.env"
API = "https://api.cloudflare.com/client/v4"


def read_account_file(path):
    """(account id, token). Lines like KEY=value; everything except the two names is ignored."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise Refused(f"{path} has to be your own file with mode 600")
            lines = file.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise Refused(f"cannot read {path}: {type(e).__name__}")
    values = {}
    for line in lines:
        name, _, value = line.partition("=")
        if name.strip() in values:
            raise Refused(f"{name.strip()} is in {path} twice")
        if name.strip() in ("CF_ACCOUNT_ID", "CF_ADMIN_TOKEN"):
            values[name.strip()] = value.strip()
    # No message repeats a value, because a mistake in the file could have put a secret anywhere.
    for name in ("CF_ACCOUNT_ID", "CF_ADMIN_TOKEN"):
        if not values.get(name) or values[name].startswith("REPLACE"):
            raise Refused(f"{name} is missing in {path}")
    if not re.fullmatch("[0-9a-f]{32}", values["CF_ACCOUNT_ID"]):
        raise Refused(f"CF_ACCOUNT_ID in {path} has to be 32 hex digits")
    if values["CF_ADMIN_TOKEN"].startswith("cfut_"):
        raise Refused("CF_ADMIN_TOKEN is a token of a user login (cfut_), which could reach several accounts. Create an account token: Manage account > Account API tokens")
    if not re.fullmatch("cfat_[A-Za-z0-9_-]{20,200}", values["CF_ADMIN_TOKEN"]):
        raise Refused(f"CF_ADMIN_TOKEN in {path} has to be an account token, which starts with cfat_")
    return values["CF_ACCOUNT_ID"], values["CF_ADMIN_TOKEN"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):  # a redirect would carry the token to another address
        return None


def read_error(error):
    """The text of an error is only for the message, so it does not matter if it is cut off."""
    try:
        return error.read()
    except (OSError, http.client.HTTPException):
        return b""


class Cloudflare:
    def __init__(self, account_id, token):
        self.account_id, self.token = account_id, token
        self.may_write = False
        self.hidden = {account_id: "<account>", token: "<token>"}

    def redact(self, text):
        """Takes out everything that identifies the account, also from messages of Cloudflare."""
        for value, shown in self.hidden.items():
            text = text.replace(value, shown)
        text = re.sub(r"\b[0-9a-f]{32}\b", "<id>", text)  # ids of other accounts and zones
        return re.sub(r"cf[a-z]{1,4}_[A-Za-z0-9_-]{8,}", "<token>", re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<e-mail address>", text))

    def request(self, method, path, body=None, headers=None):
        """(HTTP status, answer). path may contain {account}."""
        if method != "GET" and not self.may_write:
            raise AssertionError(f"{method} {path} without --write")
        request = urllib.request.Request(API + path.replace("{account}", self.account_id), method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "User-Agent": "maven-repository-settings"} | (headers or {}))
        try:
            with urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({})).open(request, timeout=60) as response:
                status, text = response.status, response.read()
        except urllib.error.HTTPError as e:
            status, text = e.code, read_error(e)
        except (OSError, http.client.HTTPException) as e:
            raise Refused(self.redact(f"no answer from Cloudflare to {method} {path}: {e}"))
        try:
            answer = json.loads(text)
        except ValueError:
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    def get(self, path, permission, absent_codes=(404,), headers=None):
        """The result, or None if Cloudflare says that it does not exist."""
        status, answer = self.request("GET", path, headers=headers)
        if status in absent_codes:
            return None
        return self.result("GET", path, status, answer, permission)

    def write(self, method, path, body, permission):
        return self.result(method, path, *self.request(method, path, body), permission)

    def result(self, method, path, status, answer, permission):
        if status == 200 and answer.get("success") is True:
            return answer.get("result")
        errors = "; ".join(f"{e.get('code')} {e.get('message')}" for e in answer.get("errors") or [] if isinstance(e, dict))
        hint = f". Does the token have the permission {permission}?" if status in (401, 403) else ""
        raise Refused(self.redact(f"{method} {path}: HTTP {status} {errors}{hint}"))

    def check_token(self):
        """The token belongs to exactly this account. Returns the time when it expires."""
        status, answer = self.request("GET", "/accounts/{account}/tokens/verify")
        if status != 200 or answer.get("success") is not True:
            raise Refused(f"CF_ADMIN_TOKEN is not a token of the account CF_ACCOUNT_ID (HTTP {status})")
        result = answer.get("result") or {}
        if result.get("status") != "active":
            raise Refused(f"CF_ADMIN_TOKEN is not active, its status is {result.get('status')}")
        return result.get("expires_on") or "never"

    def zone(self, name):
        zones = self.get(f"/zones?name={name}", "Zone: Read", absent_codes=())
        if len(zones) != 1 or zones[0]["name"] != name:
            raise Refused(f"the token does not see exactly one zone {name}. Is the zone in this account, and does the token have the permission Zone: Read for it?")
        if zones[0]["account"]["id"] != self.account_id:
            raise Refused(f"the zone {name} belongs to another account than CF_ACCOUNT_ID")
        self.hidden[zones[0]["id"]] = "<zone>"
        return zones[0]
