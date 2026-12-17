import tempfile
import unittest
from pathlib import Path

import support
import configuration
from refused import Refused

VALID = '''
signer_workflow = "framefork/x/.github/workflows/release.yml"
lock_digits = ["0", "1"]
[[library]]
name = "acorn"
repository = "framefork/acorn"
repository_id = 7
default_branch = "main"
signing_key = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
maven_central_versions = ["0.1.0"]
artifacts = ["org/framefork/acorn"]
'''
SECOND = VALID[VALID.index("[[library]]"):].replace('"acorn"', '"oak"').replace("framefork/acorn", "framefork/oak").replace("= 7", "= 8")


def load(text):
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "libraries.toml").write_text(text)
        return configuration.load(directory)


class ConfigurationTest(unittest.TestCase):
    def refuses(self, text, message):
        with self.assertRaisesRegex(Refused, message) as refused:
            load(text)
        self.assertNotIn("\n", str(refused.exception))

    def test_the_file_of_this_repository(self):
        real = configuration.load(support.ROOT)
        for library in real.libraries:
            self.assertTrue((real.keys / f"{library.signing_key}.asc").is_file(), library.name)
        plugins = real.library("gradle-plugins")
        self.assertEqual(plugins.maven_central_versions, ["0.1.0", "0.2.0", "0.3.0", "0.4.0", "0.5.0", "0.6.0", "0.7.0", "0.7.1", "0.7.2", "0.7.3"], "this list must never change")
        self.assertEqual(real.lock_digits, list("0123456789"), "the bucket has lock rules for all ten")
        self.assertEqual(real.signer_workflow, "framefork/framefork-gradle-plugins/.github/workflows/shared-maven-repository-release.yml")

    def test_accepts_two_libraries(self):
        self.assertEqual(load(VALID + SECOND).library("oak").repository_id, 8)

    def test_unknown_library(self):
        with self.assertRaisesRegex(Refused, "'pine' is not a library"):
            load(VALID).library("pine")

    def test_not_toml_or_wrong_names(self):
        self.refuses("x = ", "libraries.toml")
        self.refuses(VALID + 'color = "red"', "color")
        self.refuses(VALID.replace("default_branch", "branch"), "branch")
        self.refuses(VALID + '"a\\n::error::b" = 1', r"a\\+n::error::b")
        self.refuses(VALID.split("[[library]]")[0], "library")
        self.refuses(VALID.split("[[library]]")[0] + "library = [5]", "mapping")

    def test_values(self):
        for before, after, message in [
            ('"acorn"', '"Acorn"', "name 'Acorn'"),
            ("framefork/acorn", "somebody/acorn", "repository 'somebody/acorn'"),
            ("= 7", '= "7"', "repository_id has to be a whole number"),
            ('"main"', '"--help"', "default_branch '--help'"),
            ('"main"', '"main"\nknown_lost_releases = ["v0.8.0"]', "version 'v0.8.0'"),
            ("A" * 40, "A" * 16, "signing_key"),
            ('["org/framefork/acorn"]', "[]", "no artifacts"),
            ('["0", "1"]', "[]", "lock_digits has to be"),
            ('["0", "1"]', '["0", "10"]', "lock_digits has to be"),
            ("framefork/x/", "somebody/x/", "signer_workflow"),
            ('["0.1.0"]', '["0.1.0-SNAPSHOT"]', "version '0.1.0-SNAPSHOT'"),
            ("= 7", "= 0", "repository_id is not valid"),
            ("= 7", "= true", "repository_id has to be a whole number, not 'True'"),
            ('"acorn"', "5", "name has to be a text, not '5'"),
            ('"framefork/x/.github/workflows/release.yml"', "5", "signer_workflow has to be a text"),
            ('["0", "1"]', '"01"', "lock_digits has to be a list of texts"),
            ('["0", "1"]', "[0]", "lock_digits has to be a list of texts"),
            ('["0.1.0"]', "[1]", "maven_central_versions has to be a list of texts"),
            ('["org/framefork/acorn"]', '"org/framefork/acorn"', "artifacts has to be a list of texts"),
            ('"acorn"', '"x\\n::error::y"', r"name 'x\\n::error::y'"),
            ('"acorn"', f'"{"X" * 9000}"', r"X\.\.\. \(9002 characters\)"),
        ]:
            with self.subTest(after):
                self.assertIn(before, VALID)
                self.refuses(VALID.replace(before, after, 1) if before != "framefork/acorn" else VALID.replace('"framefork/acorn"', f'"{after}"'), message)

    def test_artifact_directories(self):
        for artifact in ["org/acorn", "/org/framefork/acorn", "org/framefork/../acorn", "org/framefork/acorn/", "org//framefork/acorn", "org/framefork/acorn/0.1.0/evil", "org/framefork/acörn", "org/framefork/acorn."]:
            with self.subTest(artifact):
                self.refuses(VALID.replace("org/framefork/acorn", artifact), "artifact")

    def test_nothing_belongs_to_two_libraries(self):
        self.refuses(VALID + SECOND.replace("org/framefork/oak", "org/framefork/acorn"), "artifact org/framefork/acorn is there twice")
        self.refuses(VALID + SECOND.replace('"framefork/oak"', '"framefork/acorn"'), "repository framefork/acorn is there twice")
        self.refuses(VALID + SECOND.replace("org/framefork/oak", "org/framefork/Acorn"), "artifact org/framefork/acorn is there twice, upper and lower case aside")
        self.refuses(VALID + SECOND.replace('"framefork/oak"', '"framefork/Acorn"'), "repository framefork/acorn is there twice")
        self.refuses(VALID + SECOND.replace("= 8", "= 7"), "repository_id 7 is there twice")
        self.refuses(VALID + SECOND.replace('name = "oak"', 'name = "acorn"'), "name acorn is there twice")

    def test_versions(self):
        check = load(VALID).check_version
        for version in ["0.8.0", "1.2", "1.2.3.4", "10.0.1", "0.11.0-rc-1", "0.11.0-rc1", "0.0.0"]:
            check(version)
        for version in ["", "1", "1.2.3.4.5", "0.8.0-SNAPSHOT", "v0.8.0", "0.08.0", "0.8.0\n", "0.8.0/..", "0.٣.0", "0.8.0+x"]:
            with self.subTest(version), self.assertRaisesRegex(Refused, "expected a version like"):
                check(version)
        with self.assertRaisesRegex(Refused, "no lock rules for versions that start with 2"):
            check("2.0.0")


if __name__ == "__main__":
    unittest.main()
