class Refused(Exception):
    """Something breaks a rule of this repository. The message says what, and what to do about it if that is not obvious. Nothing was changed."""


def quoted(value):
    """For every text in a message that was not checked before. Without escapes, a line break in it could write a workflow command into the log."""
    text = repr(value if isinstance(value, str) else str(value))
    return text if len(text) <= 200 else f"{text[:200]}... ({len(text)} characters)"
