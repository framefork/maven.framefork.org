import subprocess

from refused import Refused, quoted


def git(*arguments, root="."):
    """The output of a git command. Only commands whose output does not depend on the git settings of the user."""
    result = subprocess.run(["git", "-C", root, *arguments], capture_output=True, text=True, errors="surrogateescape")
    if result.returncode:
        raise Refused(f"git {arguments[0]} failed: {quoted(' '.join(result.stderr.split()))}")
    return result.stdout
