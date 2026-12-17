"""Sets up the bucket and the zone for https://maven.framefork.org. Without --write it only reads and shows what it would change.

  python3 tools/cloudflare_settings.py framefork.org maven-framefork-org [--write]

Needs ~/.config/framefork-maven/cloudflare.env with CF_ACCOUNT_ID and CF_ADMIN_TOKEN. It never removes or replaces anything that it did not make: if it
finds something else in its place, it says so and changes nothing. Running it again changes only what differs, for example after a new artifact in
libraries.toml, which needs new lock rules."""
import argparse
import json
import sys
import traceback
from pathlib import Path

import cloudflare_api
import configuration
from refused import Refused

# The only zone and bucket that this repository is for. They are arguments all the same, so that nobody changes them without knowing.
ZONE, BUCKET = "framefork.org", "maven-framefork-org"
DOMAIN = f"maven.{ZONE}"
LOCATION = "WEUR"  # cannot be changed later
HERE = f'http.host eq "{DOMAIN}"'
# Certificate authorities look for files there to check who owns the domain, partly without https.
NOT_FOR_VALIDATION = 'not starts_with(http.request.uri.path, "/.well-known/")'

# Zone-wide, because Cloudflare has no switch for a single host. They work on web requests, so they do not touch mail. framefork.org has no other web host.
BOT_SETTINGS = {
    "fight_mode": (False, "Bot Fight Mode gives build tools a challenge that they cannot pass, and no rule can make an exception"),
    "content_bots_protection": ("disabled", "blocks automated requests, which is what Gradle and Maven send"),
    "ai_bots_protection": ("disabled", "also blocks clients that only resemble an AI crawler"),
    "crawler_protection": ("disabled", "AI Labyrinth adds links to the pages"),
    "enable_js": (False, "adds a script to the pages"),
}

# One phase of Cloudflare's rules each. `ref` marks a rule as made here.
RULES = {
    "http_request_dynamic_redirect": ("Single Redirect: Edit", [
        {
            "ref": "maven_https",
            "description": "maven: http to https",
            "expression": f"({HERE} and not ssl and {NOT_FOR_VALIDATION})",
            "action": "redirect",
            "action_parameters": {"from_value": {"status_code": 301, "preserve_query_string": True, "target_url": {"expression": f'concat("https://{DOMAIN}", http.request.uri.path)'}}},
        },
        {
            # Every file that Gradle or Maven requests has an extension, so this never applies to them.
            "ref": "maven_slash",
            "description": "maven: add the slash to the address of a directory",
            "expression": f'({HERE} and not ends_with(http.request.uri.path, "/") and http.request.uri.path.extension eq "" and {NOT_FOR_VALIDATION})',
            "action": "redirect",
            "action_parameters": {"from_value": {"status_code": 302, "preserve_query_string": False, "target_url": {"expression": f'concat("https://{DOMAIN}", http.request.uri.path, "/")'}}},
        },
    ]),
    "http_request_transform": ("Transform Rules: Edit", [
        {
            "ref": "maven_index",
            "description": "maven: index.html for a directory",
            "expression": f'({HERE} and ends_with(http.request.uri.path, "/"))',
            "action": "rewrite",
            "action_parameters": {"uri": {"path": {"expression": 'concat(http.request.uri.path, "index.html")'}}},
        },
    ]),
    "http_config_settings": ("Config Rules: Edit", [
        {
            # bic refuses the user agent of Java 8. The next four change pages. security_level keeps build tools working if somebody turns on "Under Attack" mode.
            "ref": "maven_config",
            "description": "maven: deliver files unchanged and to every client",
            "expression": f"({HERE})",
            "action": "set_config",
            "action_parameters": {"bic": False, "email_obfuscation": False, "automatic_https_rewrites": False, "rocket_loader": False, "disable_rum": True, "security_level": "essentially_off"},
        },
    ]),
    "http_request_cache_settings": ("Cache Rules: Edit", [
        {
            "ref": "maven_no_cache",
            "description": "maven: no cache, so that a new version is visible at once",
            "expression": f"({HERE})",
            "action": "set_cache_settings",
            "action_parameters": {"cache": False},
        },
    ]),
}

R2 = "Workers R2 Storage: Edit"
MAX_LOCK_RULES = 1000  # Cloudflare's limit for one bucket


def lock_rules(libraries):
    """One rule for every artifact directory and first digit of a version. Locks go by prefix, so maven-metadata.xml beside the versions stays writable."""
    return [
        {"id": f"{artifact.replace('/', '.')}-{digit}", "enabled": True, "prefix": f"{artifact}/{digit}", "condition": {"type": "Indefinite"}}
        for library in libraries.libraries for artifact in library.artifacts for digit in libraries.lock_digits
    ]


def without_empty(value):
    """Cloudflare fills in empty fields that were never set."""
    if isinstance(value, dict):
        return {key: cleaned for key, item in value.items() if (cleaned := without_empty(item)) not in (None, {}, [], "")}
    return value


def unknown_answer(error):
    """For an answer of Cloudflare that does not have what the script looks for."""
    place = traceback.extract_tb(error.__traceback__)[-1]
    return Refused(f"unexpected {type(error).__name__}: {error} (line {place.lineno} of {Path(place.filename).name}). Cloudflare probably gave an answer that this script does not know")


class Settings:
    """Each method compares one setting with what it should be, shows the difference, and writes it if the client may write."""

    def __init__(self, cloudflare, zone, libraries, output):
        self.cloudflare, self.zone, self.libraries, self.output = cloudflare, zone, libraries, output
        self.bucket = "/accounts/{account}/r2/buckets/" + BUCKET
        self.changes, self.problems, self.bucket_exists = 0, 0, False

    def run(self):
        """The order matters: the domain makes the bucket public, so it comes last, after the locks and the rules."""
        for step in (self.check_zone, self.set_bucket, self.set_development_address, self.set_locks, self.set_bots, self.set_rules, self.set_domain):
            try:
                try:
                    step()
                except (KeyError, IndexError, TypeError, AttributeError) as e:
                    raise unknown_answer(e)
            except Refused as e:
                self.problems += 1
                self.output(f"  REFUSED {e}")
                if self.cloudflare.may_write:  # otherwise go on, to show all problems at once
                    raise

    def compare(self, what, before, after, write, why=""):
        if before == after:
            self.output(f"  same    {what}: {self.show(after)}")
            return
        self.changes += 1
        self.output(f"  CHANGE  {what}{f' ({why})' if why else ''}\n            before: {self.show(before)}\n            after:  {self.show(after)}")
        if self.cloudflare.may_write:
            write()

    @staticmethod
    def show(value):
        return value if isinstance(value, str) else json.dumps(value)

    def check_zone(self):
        self.output(f"Zone {self.zone['name']}")
        self.output(f"  status {self.zone['status']}, plan {self.zone.get('plan', {}).get('name')}")
        if self.zone["status"] != "active":
            raise Refused("the zone is not active, so the domain would get no certificate. The name servers at the registrar have to be Cloudflare's first")

    def set_bucket(self):
        self.output(f"Bucket {BUCKET}")
        for jurisdiction in ("eu", "us"):
            if self.cloudflare.get(self.bucket, R2, headers={"cf-r2-jurisdiction": jurisdiction}):
                raise Refused(f"there is a bucket with this name in the jurisdiction {jurisdiction}. This one has to have none. Delete it by hand if it is empty")
        bucket = self.cloudflare.get(self.bucket, R2)
        self.bucket_exists = bucket is not None
        wanted = f"exists, location {LOCATION}, storage class Standard, no jurisdiction"
        self.compare("bucket", "does not exist" if bucket is None else self.describe_bucket(bucket), wanted, self.create_bucket)

    @staticmethod
    def describe_bucket(bucket):
        if (found := (str(bucket.get("location")).upper(), bucket.get("jurisdiction"))) != (LOCATION, "default"):
            raise Refused(f"the bucket has location and jurisdiction {found}, expected {(LOCATION, 'default')}. "
                          "Neither can be changed, and a new bucket with the same name would get the same location again. Use another name: BUCKET in this file")
        if bucket.get("storage_class") != "Standard":
            raise Refused(f"the bucket has the storage class {bucket.get('storage_class')}, expected Standard. This script does not change it. Correct it by hand")
        return f"exists, location {LOCATION}, storage class Standard, no jurisdiction"

    def create_bucket(self):
        self.cloudflare.write("POST", "/accounts/{account}/r2/buckets", {"name": BUCKET, "locationHint": LOCATION.lower(), "storageClass": "Standard"}, R2)
        self.describe_bucket(self.cloudflare.get(self.bucket, R2, absent_codes=()))  # the location is only a hint
        self.bucket_exists = True

    def read_bucket(self, path, absent):
        """A setting of the bucket. Before the bucket exists, the value that a new one has."""
        return self.cloudflare.get(self.bucket + path, R2, absent_codes=()) if self.bucket_exists else absent

    def set_development_address(self):
        enabled = self.read_bucket("/domains/managed", {"enabled": False})["enabled"]
        self.compare("public r2.dev address", enabled, False, lambda: self.cloudflare.write("PUT", self.bucket + "/domains/managed", {"enabled": False}, R2),
                     "it would go around every rule of the zone")

    def missing_locks(self):
        """(the rules that exist, the ones that are missing)."""
        existing = self.read_bucket("/lock", {"rules": []}).get("rules") or []
        rules = lock_rules(self.libraries)
        for which, ids in {"the bucket has": [rule["id"] for rule in existing], "libraries.toml gives": [rule["id"] for rule in rules]}.items():
            if twice := {id for id in ids if ids.count(id) > 1}:
                raise Refused(f"{which} two lock rules with the id {min(twice)}. One of them would be lost")
        wanted = {rule["id"]: rule for rule in rules}
        for rule in existing:
            if rule["id"] in wanted and rule != wanted[rule["id"]]:
                raise Refused(f"the lock rule {rule['id']} exists with other values: {json.dumps(rule)}. Correct it by hand")
        return existing, [rule for id, rule in wanted.items() if id not in {rule["id"] for rule in existing}]

    def set_locks(self):
        self.output("Lock rules: as long as they are there, no file under these prefixes can be overwritten or deleted. The upload key cannot remove them, an administrator can")
        existing, missing = self.missing_locks()
        if len(existing) + len(missing) > MAX_LOCK_RULES:
            raise Refused(f"{len(existing) + len(missing)} lock rules would be needed, but a bucket can have only {MAX_LOCK_RULES}. Fewer lock_digits in libraries.toml need fewer rules")
        wanted = {rule["id"] for rule in lock_rules(self.libraries)}
        for rule in existing:
            self.output(f"  {'same   ' if rule['id'] in wanted else 'kept, not in libraries.toml:'} {rule['prefix']}")
        for rule in missing:
            self.changes += 1
            self.output(f"  CHANGE  new rule {rule['prefix']}")
        if missing and self.cloudflare.may_write:
            # The request replaces the whole list, so it has to repeat the existing rules.
            self.cloudflare.write("PUT", self.bucket + "/lock", {"rules": existing + missing}, R2)

    def set_bots(self):
        self.output(f"Bot settings, for all web requests to {ZONE}")
        path = f"/zones/{self.zone['id']}/bot_management"
        present = self.cloudflare.get(path, "Bot Management: Edit", absent_codes=())
        if "fight_mode" not in present:
            raise Refused("Cloudflare does not say whether Bot Fight Mode is on. Look at it in the dashboard: Security > Settings")
        for name, (wanted, why) in BOT_SETTINGS.items():
            if name not in present:
                self.output(f"  none    {name}: this zone does not have the setting")
                continue
            self.compare(name, present[name], wanted, lambda name=name, wanted=wanted: self.cloudflare.write("PUT", path, {name: wanted}, "Bot Management: Edit"), why)

    def set_rules(self):
        self.output(f"Rules, only for {DOMAIN}")
        problems = []
        for phase, (permission, wanted) in RULES.items():
            try:
                self.set_phase(phase, permission, wanted)
            except Refused as e:
                problems.append(str(e))
        if problems:
            raise Refused("\n          ".join(problems))

    def set_phase(self, phase, permission, wanted):
        path = f"/zones/{self.zone['id']}/rulesets/phases/{phase}/entrypoint"
        present = (self.cloudflare.get(path, permission) or {}).get("rules") or []
        refs = [rule["ref"] for rule in wanted]
        if foreign := [rule for rule in present if rule.get("ref") not in refs]:
            names = ", ".join(repr(rule.get("description") or rule.get("ref")) for rule in foreign)
            raise Refused(f"{phase} has rules that this script did not make: {names}. The request would replace them. Add them to RULES here, or remove them by hand")
        before = {rule["ref"]: without_empty({key: rule.get(key) for key in ("description", "expression", "action", "action_parameters", "enabled")}) for rule in present}
        after = {rule["ref"]: without_empty({key: value for key, value in rule.items() if key != "ref"} | {"enabled": True}) for rule in wanted}
        writes = []
        for ref in refs:
            self.compare(after[ref]["description"], before.get(ref, "no rule"), after[ref], lambda: writes.append(ref))
        if sorted(before) == sorted(refs) and list(before) != refs:  # the same rules in another order
            self.compare(f"order in {phase}", list(before), refs, lambda: writes.append(phase))
        if writes:
            self.cloudflare.write("PUT", path, {"rules": [rule | {"enabled": True} for rule in wanted]}, permission)

    def set_domain(self):
        self.output(f"Domain {DOMAIN}, which makes the bucket public")
        domains = self.read_bucket("/domains/custom", {"domains": []}).get("domains") or []
        if others := [domain["domain"] for domain in domains if domain["domain"] != DOMAIN]:
            raise Refused(f"the bucket is also public at {', '.join(others)}, where the rules do not apply")
        present = domains[0] if domains else None
        if not present and (records := self.cloudflare.get(f"/zones/{self.zone['id']}/dns_records?name={DOMAIN}", "DNS: Edit", absent_codes=())):
            raise Refused(f"{DOMAIN} has a DNS record already ({', '.join(record['type'] for record in records)}). Remove it by hand if nothing uses it")
        wanted = {"enabled": True, "minTLS": "1.2"}
        self.compare("domain", {key: present.get(key) for key in wanted} if present else "not connected", wanted, lambda: self.connect_domain(present, wanted))
        if present:
            self.output(f"  status  {json.dumps(present.get('status'))}")

    def connect_domain(self, present, wanted):
        if self.missing_locks()[1]:
            raise Refused("the lock rules are not complete, so the bucket must not become public")
        if present:
            self.cloudflare.write("PUT", f"{self.bucket}/domains/custom/{DOMAIN}", wanted, R2)
        else:
            self.cloudflare.write("POST", f"{self.bucket}/domains/custom", {"domain": DOMAIN, "zoneId": self.zone["id"]} | wanted, R2)


def main(arguments, output=print):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("zone", choices=[ZONE])
    parser.add_argument("bucket", choices=[BUCKET])
    parser.add_argument("--write", action="store_true", help="make the changes")
    options = parser.parse_args(arguments)
    libraries = configuration.load(Path(__file__).resolve().parent.parent)
    cloudflare = cloudflare_api.Cloudflare(*cloudflare_api.read_account_file(cloudflare_api.ACCOUNT_FILE))
    try:
        set_up(cloudflare, libraries, options, output)
    # No error leaves this script as it is: its text, and the values in a traceback, could identify the account.
    except Refused as e:
        raise Refused(cloudflare.redact(str(e))) from None
    except Exception as e:
        raise Refused(cloudflare.redact(str(unknown_answer(e)))) from None


def set_up(cloudflare, libraries, options, output):
    def show(text):
        output(cloudflare.redact(text))

    def run():
        settings = Settings(cloudflare, cloudflare.zone(options.zone), libraries, show)
        settings.run()
        return settings

    show(f"Token of this account, active, expires {cloudflare.check_token()}")
    plan = run()
    if plan.problems:
        raise Refused(f"{plan.problems} problem(s), see REFUSED above. Nothing was changed")
    if not options.write:
        show(f"{plan.changes} change(s). Nothing was changed; --write makes them" if plan.changes else "Everything is as it should be")
        return
    if plan.changes:
        show("\nWRITING")
        cloudflare.may_write = True
        try:
            run()
        finally:
            cloudflare.may_write = False
        show("\nREADING BACK")
        if (after := run()).changes or after.problems:
            raise Refused(f"{after.changes} setting(s) are still different after writing, see CHANGE above")
    show("Everything is as it should be")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Refused as e:
        sys.exit(f"REFUSED: {e}")
