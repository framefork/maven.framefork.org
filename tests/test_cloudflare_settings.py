"""Runs the settings script against an imitation of Cloudflare's API that keeps its state. Nothing here reaches Cloudflare, and no real account file is read."""
import copy
import dataclasses
import http.server
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import support  # noqa: F401
import cloudflare_api
import cloudflare_settings
import configuration
from refused import Refused

ACCOUNT, OTHER_ACCOUNT, ZONE_ID = "a1" * 16, "b2" * 16, "c3" * 16
TOKEN = "cfat_" + "SecretOfTheTest0123456789"
ARGUMENTS = ["framefork.org", "maven-framefork-org"]
BUCKET = "/accounts/{account}/r2/buckets/maven-framefork-org"
PHASES = ("http_request_dynamic_redirect", "http_request_transform", "http_config_settings", "http_request_cache_settings")


# Everything that the first run sends, written out. Whoever changes a setting has to change it here too. This is what the account got on 2026-12-17.
HOST = '(http.host eq "maven.framefork.org"'
ARTIFACTS = [
    "org/framefork/build/framefork-gradle-plugins",
    "org/framefork/build/org.framefork.build.gradle.plugin",
    "org/framefork/build/library-published/org.framefork.build.library-published.gradle.plugin",
    "org/framefork/build/library-internal/org.framefork.build.library-internal.gradle.plugin",
    "org/framefork/build/auto-service/org.framefork.build.auto-service.gradle.plugin",
]
LOCKS = [{"id": f"{artifact.replace('/', '.')}-{digit}", "enabled": True, "prefix": f"{artifact}/{digit}", "condition": {"type": "Indefinite"}} for artifact in ARTIFACTS for digit in range(10)]
REDIRECTS = [
    {"ref": "maven_https", "description": "maven: http to https", "enabled": True, "action": "redirect",
     "expression": HOST + ' and not ssl and not starts_with(http.request.uri.path, "/.well-known/"))',
     "action_parameters": {"from_value": {"status_code": 301, "preserve_query_string": True, "target_url": {"expression": 'concat("https://maven.framefork.org", http.request.uri.path)'}}}},
    {"ref": "maven_slash", "description": "maven: add the slash to the address of a directory", "enabled": True, "action": "redirect",
     "expression": HOST + ' and not ends_with(http.request.uri.path, "/") and http.request.uri.path.extension eq "" and not starts_with(http.request.uri.path, "/.well-known/"))',
     "action_parameters": {"from_value": {"status_code": 302, "preserve_query_string": False, "target_url": {"expression": 'concat("https://maven.framefork.org", http.request.uri.path, "/")'}}}},
]
REWRITE = {"ref": "maven_index", "description": "maven: index.html for a directory", "enabled": True, "action": "rewrite", "expression": HOST + ' and ends_with(http.request.uri.path, "/"))',
           "action_parameters": {"uri": {"path": {"expression": 'concat(http.request.uri.path, "index.html")'}}}}
CONFIG = {"ref": "maven_config", "description": "maven: deliver files unchanged and to every client", "enabled": True, "action": "set_config", "expression": HOST + ")",
          "action_parameters": {"bic": False, "email_obfuscation": False, "automatic_https_rewrites": False, "rocket_loader": False, "disable_rum": True, "security_level": "essentially_off"}}
CACHE = {"ref": "maven_no_cache", "description": "maven: no cache, so that a new version is visible at once", "enabled": True, "action": "set_cache_settings", "expression": HOST + ")",
         "action_parameters": {"cache": False}}
FIRST_RUN = [
    ("POST", "/accounts/{account}/r2/buckets", {"name": "maven-framefork-org", "locationHint": "weur", "storageClass": "Standard"}),
    ("PUT", BUCKET + "/domains/managed", {"enabled": False}),
    ("PUT", BUCKET + "/lock", {"rules": LOCKS}),
    ("PUT", "/zones/{zone}/bot_management", {"fight_mode": False}),
    ("PUT", "/zones/{zone}/bot_management", {"content_bots_protection": "disabled"}),
    ("PUT", "/zones/{zone}/bot_management", {"ai_bots_protection": "disabled"}),
    ("PUT", "/zones/{zone}/bot_management", {"crawler_protection": "disabled"}),
    ("PUT", "/zones/{zone}/bot_management", {"enable_js": False}),
    ("PUT", "/zones/{zone}/rulesets/phases/http_request_dynamic_redirect/entrypoint", {"rules": REDIRECTS}),
    ("PUT", "/zones/{zone}/rulesets/phases/http_request_transform/entrypoint", {"rules": [REWRITE]}),
    ("PUT", "/zones/{zone}/rulesets/phases/http_config_settings/entrypoint", {"rules": [CONFIG]}),
    ("PUT", "/zones/{zone}/rulesets/phases/http_request_cache_settings/entrypoint", {"rules": [CACHE]}),
    ("POST", BUCKET + "/domains/custom", {"domain": "maven.framefork.org", "zoneId": ZONE_ID, "enabled": True, "minTLS": "1.2"}),
]


class FakeCloudflare(http.server.BaseHTTPRequestHandler):
    state, log = {}, []

    def log_message(self, *_):
        pass

    def answer(self, status, result=None, errors=()):
        body = json.dumps({"success": status == 200, "result": result, "errors": list(errors)}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def break_answer(self, content):
        """content: bytes of an answer that is cut off, or the result of a complete one."""
        if not isinstance(content, bytes):
            return self.answer(200, content)
        self.send_response(503 if content == b"an error" else 200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = True

    def handle_request(self):
        state, (path, _, query) = self.state, self.path.partition("?")
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
        self.log.append((self.command, path.replace(ACCOUNT, "{account}").replace(ZONE_ID, "{zone}"), body))
        if self.headers["Authorization"] != f"Bearer {TOKEN}" or (path.startswith("/accounts/") and not path.startswith(f"/accounts/{ACCOUNT}/")):
            return self.answer(403, errors=[{"code": 10000, "message": f"Authentication error for {TOKEN} of owner@example.org, {path}"}])
        if any(part in path for part in state["denied"]):
            return self.answer(403, errors=[{"code": 10000, "message": f"Authentication error for {TOKEN} of owner@example.org in {ACCOUNT}"}])
        if path.endswith(state.get("broken", ("-",))[0]):
            return self.break_answer(state["broken"][1])
        if self.command != "GET":
            state.pop("on_write", lambda: None)()
        path = path.replace(f"/accounts/{ACCOUNT}", "").replace(f"/zones/{ZONE_ID}", "/zone")
        if state.get("ignore_writes") and self.command != "GET":
            return self.answer(200, {})
        if path == "/tokens/verify":
            return self.answer(200, state["token"])
        if path == "/zones":
            return self.answer(200, [zone for zone in state["zones"] if urllib.parse.parse_qs(query)["name"] == [zone["name"]]])
        if path == "/zone/dns_records":
            return self.answer(200, state["dns"])
        if path == "/zone/bot_management":
            if self.command == "PUT":
                state["bots"].update(body)
            return self.answer(200, state["bots"])
        if match := re.fullmatch("/zone/rulesets/phases/([a-z_]+)/entrypoint", path):
            if self.command == "PUT":
                # Cloudflare adds fields and defaults of its own.
                state["phases"][match[1]] = [rule | {"id": "x", "version": "1", "last_updated": "now", "action_parameters": rule["action_parameters"] | {"added": {}}} for rule in body["rules"]]
            rules = state["phases"].get(match[1])
            return self.answer(404, errors=[{"code": 10003, "message": "could not find entrypoint ruleset"}]) if rules is None else self.answer(200, {"rules": rules})
        if path == "/r2/buckets" and self.command == "POST":
            state["bucket"] = {"name": body["name"], "location": state["next_location"], "storage_class": body["storageClass"], "jurisdiction": "default"}
            return self.answer(200, state["bucket"])
        bucket = state["jurisdictions"].get(self.headers.get("cf-r2-jurisdiction"), None) if self.headers.get("cf-r2-jurisdiction") else state["bucket"]
        if bucket is None:
            return self.answer(404, errors=[{"code": 10006, "message": "The specified bucket does not exist."}])
        path = path.removeprefix("/r2/buckets/maven-framefork-org")
        if path == "":
            return self.answer(200, bucket)
        if path == "/domains/managed":
            if self.command == "PUT":
                state["managed"] = body["enabled"]
            return self.answer(200, {"enabled": state["managed"], "domain": "pub-x.r2.dev"})
        if path == "/lock":
            if self.command == "PUT":
                state["locks"] = body["rules"]
            return self.answer(200, {"rules": state["locks"]})
        if path.startswith("/domains/custom"):
            if self.command != "GET":
                state["domains"] = [{"domain": "maven.framefork.org", "status": {"ssl": "pending"}} | body]
            return self.answer(200, {"domains": state["domains"]})
        raise AssertionError(f"{self.command} {path} is not imitated")

    do_GET = do_PUT = do_POST = do_PATCH = do_DELETE = handle_request


class SettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCloudflare)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "cloudflare.env"
        self.write_account_file()
        self.state = FakeCloudflare.state = {
            "token": {"id": "t", "status": "active", "expires_on": "2030-01-01T00:00:00Z"},
            "zones": [{"id": ZONE_ID, "name": "framefork.org", "status": "active", "account": {"id": ACCOUNT}, "plan": {"name": "Free Website"}}],
            "bucket": None, "jurisdictions": {}, "next_location": "WEUR", "managed": False, "locks": [], "domains": [], "dns": [], "denied": [], "phases": {},
            "bots": {"fight_mode": True, "ai_bots_protection": "block", "crawler_protection": "disabled", "enable_js": True, "is_robots_txt_managed": True},
        }
        FakeCloudflare.log = []
        for name, value in {"API": self.url, "ACCOUNT_FILE": self.file}.items():
            patch = mock.patch.object(cloudflare_api, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def write_account_file(self, mode=0o600, **changes):
        values = {"CF_ACCOUNT_ID": ACCOUNT, "CF_ADMIN_TOKEN": TOKEN, "R2_TOKEN_VALUE": "REPLACE_ME"} | changes
        self.file.unlink(missing_ok=True)
        self.file.write_text("# a comment\n\n" + "".join(f"{name}={value}\n" for name, value in values.items() if value is not None))
        self.file.chmod(mode)

    def run_script(self, *more):
        """(output, message of Refused or None)"""
        lines, refused = [], None
        FakeCloudflare.log.clear()
        try:
            cloudflare_settings.main([*ARGUMENTS, *more], lines.append)
        except Refused as e:
            refused = str(e)
        text = "\n".join(lines)
        for secret in (TOKEN, ACCOUNT, ZONE_ID, "owner@example.org"):
            self.assertNotIn(secret, text + str(refused))
        return text, refused

    def writes(self):
        return [(method, path, body) for method, path, body in FakeCloudflare.log if method != "GET"]

    def refuses(self, message):
        """Refused before any write, although --write is given, and nothing has changed."""
        before = copy.deepcopy(self.state)
        output, refused = self.run_script("--write")
        self.assertIsNotNone(refused, output)
        self.assertRegex(f"{output}\n{refused}", message)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.state, before)

    # The account

    def test_account_file(self):
        for changes, message in [
            ({"CF_ADMIN_TOKEN": "cfut_" + "x" * 40}, "token of a user login"),
            ({"CF_ADMIN_TOKEN": "x" * 40}, "has to be an account token"),
            ({"CF_ADMIN_TOKEN": "REPLACE_WITH_TOKEN"}, "CF_ADMIN_TOKEN is missing"),
            ({"CF_ADMIN_TOKEN": None}, "CF_ADMIN_TOKEN is missing"),
            ({"CF_ACCOUNT_ID": "REPLACE"}, "CF_ACCOUNT_ID is missing"),
            ({"CF_ACCOUNT_ID": "my account"}, "32 hex digits"),
            ({"mode": 0o644}, "mode 600"),
        ]:
            with self.subTest(message):
                self.write_account_file(**changes)
                self.refuses(message)
                self.assertEqual(FakeCloudflare.log, [], "nothing is sent")
        self.write_account_file()
        self.file.write_text(self.file.read_text() + f"CF_ADMIN_TOKEN={TOKEN}\n")
        self.refuses("twice")
        self.file.unlink()
        self.refuses("cannot read")
        self.file.symlink_to("/dev/null")
        self.refuses("cannot read")

    def test_environment_is_ignored(self):
        with mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "cfat_" + "y" * 40, "CF_ADMIN_TOKEN": "cfat_" + "y" * 40, "CF_ACCOUNT_ID": OTHER_ACCOUNT, "CLOUDFLARE_ACCOUNT_ID": OTHER_ACCOUNT}):
            self.assertIsNone(self.run_script()[1])
        self.assertTrue(all("{account}" in path or path.startswith("/zones") for _, path, _ in FakeCloudflare.log))

    def test_token_of_another_account(self):
        self.write_account_file(CF_ACCOUNT_ID=OTHER_ACCOUNT)
        self.refuses(r"CF_ADMIN_TOKEN is not a token of the account CF_ACCOUNT_ID \(HTTP 403\)")

    def test_expired_token(self):
        self.state["token"]["status"] = "expired"
        self.refuses("not active, its status is expired")

    def test_zone(self):
        self.state["zones"][0]["account"]["id"] = OTHER_ACCOUNT
        self.refuses("belongs to another account")
        self.state["zones"][0]["account"]["id"] = ACCOUNT
        self.state["zones"][0]["status"] = "pending"
        self.refuses("the zone is not active")
        self.state["zones"] = []
        self.refuses("does not see exactly one zone framefork.org")

    def test_only_this_zone_and_bucket(self):
        for arguments in (["example.org", "maven-framefork-org"], ["framefork.org", "photos"], []):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                cloudflare_settings.main(arguments, lambda _: None)
        self.assertEqual(FakeCloudflare.log, [])

    # Without --write

    def test_only_reads_without_the_flag(self):
        before = copy.deepcopy(self.state)
        output, refused = self.run_script()
        self.assertIsNone(refused)
        self.assertEqual(self.state, before)
        self.assertEqual({method for method, _, _ in FakeCloudflare.log}, {"GET"})
        self.assertIn("Nothing was changed; --write makes them", output)
        self.assertNotIn("order in", output)
        for text in ("before: does not exist", "new rule org/framefork/build/framefork-gradle-plugins/0", "before: true\n            after:  false", "maven: add the slash", "before: not connected"):
            self.assertIn(text, output)

    def test_the_client_itself_refuses_to_write(self):
        client = cloudflare_api.Cloudflare(ACCOUNT, TOKEN)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(AssertionError):
                client.request(method, "/zones", {})
        self.assertEqual(FakeCloudflare.log, [])

    def test_shows_every_missing_permission_at_once(self):
        self.state["denied"] = ["/bot_management", "http_config_settings", "http_request_transform", "/dns_records"]
        self.refuses(r"(?s)permission Bot Management: Edit.*Transform Rules: Edit.*Config Rules: Edit.*DNS: Edit.*3 problem")

    # With --write

    def test_writes_everything_and_a_second_run_changes_nothing(self):
        output, refused = self.run_script("--write")
        self.assertIsNone(refused, output)
        self.assertTrue(output.endswith("Everything is as it should be"))
        libraries = configuration.load(support.ROOT)
        self.assertEqual({rule["prefix"] for rule in self.state["locks"]}, {f"{artifact}/{digit}" for library in libraries.libraries for artifact in library.artifacts for digit in libraries.lock_digits})
        self.assertEqual({rule["condition"]["type"] for rule in self.state["locks"]}, {"Indefinite"})
        self.assertEqual(self.state["domains"][0] | {"status": None}, {"domain": "maven.framefork.org", "zoneId": ZONE_ID, "enabled": True, "minTLS": "1.2", "status": None})
        self.assertEqual(self.state["bots"], {"fight_mode": False, "ai_bots_protection": "disabled", "crawler_protection": "disabled", "enable_js": False, "is_robots_txt_managed": True})
        self.assertEqual(set(self.state["phases"]), set(PHASES))
        self.assertTrue(all("maven.framefork.org" in rule["expression"] for rules in self.state["phases"].values() for rule in rules))
        output, refused = self.run_script("--write")
        self.assertIsNone(refused)
        self.assertEqual(self.writes(), [])
        self.assertNotIn("CHANGE", output)

    def test_everything_that_is_sent(self):
        """A bucket that Cloudflare makes with a public address, and a zone with every bot setting on the wrong side."""
        self.state["managed"] = True
        self.state["bots"] = {"fight_mode": True, "content_bots_protection": "block", "ai_bots_protection": "block", "crawler_protection": "enabled", "enable_js": True}
        self.assertIsNone(self.run_script("--write")[1])
        self.assertEqual(self.writes(), [(method, path, json.loads(json.dumps(body).replace("{zone}", ZONE_ID))) for method, path, body in FIRST_RUN])

    def test_the_domain_comes_last(self):
        self.run_script("--write")
        paths = [path for _, path, _ in self.writes()]
        self.assertEqual(paths[0], "/accounts/{account}/r2/buckets")
        self.assertEqual(paths[1], BUCKET + "/lock")
        self.assertEqual(paths[-1], BUCKET + "/domains/custom")
        self.assertEqual(paths.count(BUCKET + "/domains/custom"), 1)

    def test_no_domain_without_the_locks(self):
        self.state["ignore_writes"] = True
        self.state["bucket"] = {"name": "x", "location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        _, refused = self.run_script("--write")
        self.assertIn("the lock rules are not complete, so the bucket must not become public", refused)
        self.assertNotIn(BUCKET + "/domains/custom", [path for _, path, _ in self.writes()])

    def test_reads_back(self):
        self.run_script("--write")
        self.state["bots"]["fight_mode"], self.state["ignore_writes"] = True, True
        output, refused = self.run_script("--write")
        self.assertIn("READING BACK", output)
        self.assertIn("1 setting(s) are still different after writing", refused)

    def test_repairs_only_what_differs(self):
        self.run_script("--write")
        self.state["managed"] = True
        self.state["domains"][0]["minTLS"] = "1.0"
        self.state["phases"]["http_request_transform"][0]["enabled"] = False
        self.state["phases"]["http_config_settings"][0]["action_parameters"]["mirage"] = True
        self.state["phases"]["http_request_dynamic_redirect"].reverse()
        del self.state["locks"][3]
        self.assertIsNone(self.run_script("--write")[1])
        self.assertEqual([path for _, path, _ in self.writes()], [
            BUCKET + "/domains/managed", BUCKET + "/lock", *(f"/zones/{{zone}}/rulesets/phases/{phase}/entrypoint" for phase in PHASES[:3]), BUCKET + "/domains/custom/maven.framefork.org"])

    # What somebody else made

    def test_bucket_that_cannot_be_used(self):
        good = {"name": "maven-framefork-org", "location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        for change in ({"location": "EEUR"}, {"storage_class": "InfrequentAccess"}, {"jurisdiction": "eu"}):
            with self.subTest(change):
                self.state["bucket"] = good | change
                self.refuses("This script does not change it" if "storage_class" in change else "Neither can be changed")
        self.state["bucket"], self.state["jurisdictions"] = None, {"eu": good | {"jurisdiction": "eu"}}
        self.refuses("in the jurisdiction eu")

    def test_stops_if_the_new_bucket_is_in_another_place(self):
        self.state["next_location"] = "EEUR"
        _, refused = self.run_script("--write")
        self.assertIn("Neither can be changed", refused)
        self.assertEqual(len(self.writes()), 1)

    def test_keeps_other_lock_rules(self):
        other = {"id": "by-hand", "enabled": True, "prefix": "org/framefork/old/0", "condition": {"type": "Indefinite"}}
        self.state["bucket"] = {"location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        self.state["locks"] = [other]
        output, refused = self.run_script("--write")
        self.assertIsNone(refused)
        self.assertIn(other, self.state["locks"])
        self.assertIn("kept, not in libraries.toml: org/framefork/old/0", output)

    def test_more_digits_add_only_the_missing_rules(self):
        real = configuration.load(support.ROOT)
        with mock.patch.object(configuration, "load", lambda _: dataclasses.replace(real, lock_digits=["0", "1"])):
            self.assertIsNone(self.run_script("--write")[1])
        self.assertEqual(len(self.state["locks"]), 10)
        before = copy.deepcopy(self.state)
        self.assertIsNone(self.run_script("--write")[1])
        self.assertEqual([path for _, path, _ in self.writes()], [BUCKET + "/lock"])
        self.assertEqual(self.state["locks"][:10], before["locks"])
        self.assertEqual(len(self.state["locks"]), 50)
        self.assertEqual(self.state | {"locks": None}, before | {"locks": None})

    def test_limit_of_lock_rules(self):
        self.state["bucket"] = {"location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        others = [{"id": f"by-hand-{i}", "enabled": True, "prefix": f"x{i}", "condition": {"type": "Indefinite"}} for i in range(951)]
        self.state["locks"] = others
        self.refuses("1001 lock rules would be needed, but a bucket can have only 1000")
        self.state["locks"] = others[:950]
        self.assertIsNone(self.run_script("--write")[1])
        self.assertEqual(len(self.state["locks"]), 1000)

    def test_two_lock_rules_with_the_same_id(self):
        real = configuration.load(support.ROOT)
        artifacts = {"org/framefork/a.b/c": "x", "org/framefork/a/b.c": "x"}  # a slash and a dot look the same in an id
        with mock.patch.object(configuration, "load", lambda _: dataclasses.replace(real, libraries=[dataclasses.replace(real.libraries[0], artifacts=artifacts)])):
            self.refuses("libraries.toml gives two lock rules with the id org.framefork.a.b.c-0. One of them would be lost")
        self.state["bucket"] = {"location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        self.state["locks"] = [{"id": "by-hand", "prefix": prefix} for prefix in ("x", "y")]
        self.refuses("the bucket has two lock rules with the id by-hand")

    def test_changed_lock_rule(self):
        self.run_script("--write")
        self.state["locks"][0]["enabled"] = False
        self.refuses("exists with other values")

    def test_foreign_rules(self):
        for phase in PHASES:
            with self.subTest(phase):
                self.state["phases"] = {phase: [{"ref": "x", "description": "made by hand", "expression": "true", "action": "block"}]}
                self.refuses(f"{phase} has rules that this script did not make: 'made by hand'")

    def test_rules_of_others_survive_a_write(self):
        """In a phase that this script does not use, and in one that it does, when the rule appears only after the first look."""
        firewall, redirect = [{"ref": "x", "description": "made by hand", "expression": "true", "action": "block"}], [{"ref": "y", "description": "just made", "expression": "true", "action": "redirect"}]
        self.state["phases"] = {"http_request_firewall_custom": copy.deepcopy(firewall)}
        self.assertIsNone(self.run_script("--write")[1])
        self.assertEqual(self.state["phases"]["http_request_firewall_custom"], firewall)
        self.assertEqual(set(self.state["phases"]), {"http_request_firewall_custom", *PHASES})
        self.state["managed"] = True  # something to write before the rules
        self.state["phases"]["http_request_dynamic_redirect"] = []
        self.state["on_write"] = lambda: self.state["phases"].update(http_request_dynamic_redirect=copy.deepcopy(redirect))
        self.assertIn("http_request_dynamic_redirect has rules that this script did not make: 'just made'", self.run_script("--write")[1])
        self.assertEqual(self.state["phases"]["http_request_dynamic_redirect"], redirect)

    def test_foreign_domain_or_dns_record(self):
        self.state["dns"] = [{"type": "CNAME"}]
        self.refuses(r"maven.framefork.org has a DNS record already \(CNAME\)")
        self.state["bucket"] = {"location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        self.state["domains"] = [{"domain": "other.framefork.org", "enabled": True, "minTLS": "1.2"}]
        self.refuses("the bucket is also public at other.framefork.org")

    def test_unknown_state_of_bot_fight_mode(self):
        del self.state["bots"]["fight_mode"]
        self.refuses("does not say whether Bot Fight Mode is on")

    def test_proxy_is_ignored(self):
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "https_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertIsNone(self.run_script()[1])

    def test_broken_answers(self):
        self.state["bucket"] = {"location": "WEUR", "storage_class": "Standard", "jurisdiction": "default"}
        for path, content, message in [
            ("/lock", b'{"success"', "no answer from Cloudflare to GET /accounts/{account}/r2/buckets/maven-framefork-org/lock: IncompleteRead"),
            ("/lock", b"an error", "GET /accounts/{account}/r2/buckets/maven-framefork-org/lock: HTTP 503"),
            ("/domains/managed", {"domain": "x"}, "unexpected KeyError: 'enabled' .line [0-9]+ of cloudflare_settings.py.. Cloudflare probably gave an answer that this script does not know"),
            ("/lock", {"rules": [{"prefix": "x"}]}, "unexpected KeyError: 'id'"),
            ("/bot_management", None, "unexpected TypeError"),
            ("/domains/custom", {"domains": [{}]}, "unexpected KeyError: 'domain'"),
            ("/zones", [{"name": "framefork.org", "account": {}}], "unexpected KeyError: 'id' .line [0-9]+ of cloudflare_api.py"),
            ("/tokens/verify", ["x"], "unexpected AttributeError"),
        ]:
            with self.subTest(path=path, content=content):
                self.state["broken"] = (path, content)
                self.refuses(message)
        self.state["broken"], self.state["denied"] = ("/domains/managed", {}), ["/bot_management"]
        self.refuses(r"(?s)unexpected KeyError: 'enabled'.*permission Bot Management: Edit.*2 problem\(s\), see REFUSED above")

    def test_no_secret_in_the_last_line(self):
        """Neither from a refusal during the write nor from an error that nobody expected."""
        self.run_script("--write")
        identifying = f"{ACCOUNT} {OTHER_ACCOUNT} {ZONE_ID} {TOKEN} owner@example.org"
        self.state["phases"]["http_request_transform"] = []
        self.state["on_write"] = lambda: self.state["phases"].update(http_config_settings=[{"ref": "x", "description": identifying}])
        refused = self.run_script("--write")[1]
        self.assertIn("did not make: '<account> <id> <zone> <token> <e-mail address>'", refused)
        with mock.patch.object(cloudflare_settings.Settings, "run", side_effect=RuntimeError(identifying)):
            refused = self.run_script()[1]
        self.assertRegex(refused, "^unexpected RuntimeError: <account> <id> <zone> <token> <e-mail address> ")

    def test_outage(self):
        with mock.patch.object(cloudflare_api, "API", "http://127.0.0.1:1"):
            self.refuses("no answer from Cloudflare")


if __name__ == "__main__":
    unittest.main()
