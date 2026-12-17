"""Checks the PGP signatures with gpgv, which knows only the key it is given and no trust settings."""
import os
import subprocess
import tempfile
import time
from pathlib import Path

from refused import Refused

SHA1 = "2"  # the numbers of OpenPGP
SHA2 = {"8", "9", "10"}  # SHA-256, SHA-384, SHA-512
CLOCK_DIFFERENCE = 3600  # seconds
REVOKED, EXPIRED = "the key has been revoked", "the key has expired"


def check(files, fingerprint, keys, by_jreleaser=False, recorded=False):
    """Every file except .asc, .md5 and .sha1 has a valid signature of exactly this key. keys: the directory with <fingerprint>.asc.

    by_jreleaser: for the old versions. JReleaser signed them with SHA-1 and gave the signature the header of a message.
    recorded: the files were accepted before. Then a key that expired or was revoked since is only a warning, or no published version could be uploaded again."""
    public_key = keys / f"{fingerprint}.asc"
    if not public_key.is_file():
        raise Refused(f"the public key keys/{public_key.name} is missing")
    allowed_hashes, block = (SHA2 | {SHA1}, b"PGP MESSAGE-----") if by_jreleaser else (SHA2, b"PGP SIGNATURE-----")
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        environment = os.environ | {"GNUPGHOME": directory, "LC_ALL": "C"}
        if not is_one_block(public_key.read_bytes(), b"PGP PUBLIC KEY BLOCK-----") or subprocess.run(["gpg", "--batch", "--quiet", "--dearmor", "--output", home / "keyring", public_key], env=environment, capture_output=True).returncode:
            raise Refused(f"the public key keys/{public_key.name} is damaged")
        for path in sorted(path for path in files if not path.endswith((".asc", ".md5", ".sha1"))):
            signature = files[path + ".asc"]
            if not is_one_block(signature, block):
                raise Refused(f"{path}.asc: not exactly one block {block.decode().removesuffix('-----')}, or there is other text beside it")
            (home / "data").write_bytes(files[path])
            (home / "signature").write_bytes(signature)
            result = subprocess.run(["gpgv", "--status-fd", "1", "--keyring", home / "keyring", home / "signature", home / "data"], env=environment, capture_output=True)
            problem = find_problem(result, fingerprint, allowed_hashes)
            if recorded and problem in (REVOKED, EXPIRED):
                print(f"::warning::{path}.asc: {problem} since the version was published")
                problem = find_problem(with_good_key(result), fingerprint, allowed_hashes)
            if problem:
                raise Refused(f"{path}.asc: {problem}")


def is_one_block(text, block):
    """gpg and gpgv skip everything around a block and accept one that is cut off, but the file is published as it is."""
    return text.startswith(b"-----BEGIN " + block) and text.rstrip(b"\r\n").endswith(b"\n-----END " + block) and text.count(b"-----BEGIN") == text.count(b"-----END") == 1


def with_good_key(result):
    """The same answer of gpgv as if the key were still valid, so that everything else about the signature is checked."""
    lines = [line for line in result.stdout.splitlines() if not line.startswith((b"[GNUPG:] KEYEXPIRED ", b"[GNUPG:] KEYREVOKED"))]
    lines = [line.replace(b"[GNUPG:] EXPKEYSIG ", b"[GNUPG:] GOODSIG ").replace(b"[GNUPG:] REVKEYSIG ", b"[GNUPG:] GOODSIG ") for line in lines]
    return subprocess.CompletedProcess(result.args, result.returncode, b"\n".join(lines))


def find_problem(result, fingerprint, allowed_hashes):
    """gpgv's exit code is not enough: it also accepts the signature of an expired or a revoked key. So this reads its status lines."""
    lines = [line.split()[1:] for line in result.stdout.decode(errors="replace").splitlines() if line.startswith("[GNUPG:] ")]
    if "REVKEYSIG" in (line[0] for line in lines):
        return REVOKED
    if "EXPKEYSIG" in (line[0] for line in lines):
        return EXPIRED
    # A valid signature gives exactly these.
    if result.returncode or sorted(line[0] for line in lines) not in (["GOODSIG", "NEWSIG", "SIG_ID", "VALIDSIG"], ["GOODSIG", "KEY_CONSIDERED", "NEWSIG", "SIG_ID", "VALIDSIG"]):
        return f"not exactly one valid signature by the key {fingerprint}"
    _, key, _, timestamp, _, _, _, _, hash_algorithm, signature_class, primary_key = next(line for line in lines if line[0] == "VALIDSIG")
    if key != fingerprint or primary_key != fingerprint:
        return f"signed by the key {key} of {primary_key}, expected {fingerprint} itself"
    if hash_algorithm not in allowed_hashes:
        return "the signature uses SHA-1 or another weak hash"
    if signature_class != "00":
        return "not a signature of the exact bytes, for example one in text mode, which ignores line ends"
    if int(timestamp) > time.time() + CLOCK_DIFFERENCE:
        return "the signature has a date in the future"
    return None
