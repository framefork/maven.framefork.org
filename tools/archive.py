"""Reads the zip of a release into memory.

The zip comes from a library's release workflow, which runs the code of that library. So nothing in it is trusted: not the names, not the sizes it
declares, and nothing is ever extracted to a path. Two tools can read the same odd zip differently. So only the one form is accepted that pack.py in
framefork-gradle-plugins writes: the files that were read are packed again, and the result has to be the same zip, byte for byte."""
import re
import struct
import zipfile
from io import BytesIO

from refused import Refused, quoted

MAX_BYTES = 100 * 1024 * 1024
MAX_FILES = 1023  # GitHub attests at most 1,024 files at once: these and the zip itself
MAX_DIRECTORY_BYTES = 1024 * 1024  # enough for 1,023 names of almost 1,000 characters
MAX_NAME_LENGTH = 400

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*(?:/[A-Za-z0-9][A-Za-z0-9._+-]*)*")


def build(files):
    """The zip of {path: content}, in the form of pack.py: sorted, dated 1980, not compressed."""
    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(files):
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system, entry.external_attr = 3, 0o100644 << 16
            archive.writestr(entry, files[name])
    return output.getvalue()


def read(data):
    """{path: content} of all files in the zip."""
    if len(data) > MAX_BYTES:
        raise Refused(f"the zip has {len(data)} bytes, the limit is {MAX_BYTES}")
    check_end_record(data)
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            check_entries(entries, len(data))
            files = {entry.filename: archive.read(entry) for entry in entries}
    # zipfile has no common exception for damaged input.
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, struct.error) as e:
        raise Refused(f"the zip is damaged: {quoted(e)}")
    if build(files) != data:
        raise Refused("the zip is not in the form that the release workflow makes. Other programs could find other files in it")
    return files


def check_end_record(data):
    """zipfile reads the whole table of contents before it can count the entries. This limits the size of the table first, in the record that zipfile takes it from."""
    end = data[-22:]
    if len(end) != 22 or not end.startswith(b"PK\5\6") or data[-42:-38] == b"PK\6\7":
        raise Refused("not a complete zip, or one with a comment or in the Zip64 format, which the release workflow never makes")
    if (size := struct.unpack("<L", end[12:16])[0]) > MAX_DIRECTORY_BYTES:
        raise Refused(f"the table of contents of the zip has {size} bytes, the limit is {MAX_DIRECTORY_BYTES}")


def check_entries(entries, limit):
    """What has to be known before the contents are read: no large content, and names that can be used and printed."""
    if len(entries) > MAX_FILES:
        raise Refused(f"the zip has {len(entries)} files, the limit is {MAX_FILES}")
    for entry in entries:
        if len(entry.orig_filename) > MAX_NAME_LENGTH or not NAME.fullmatch(entry.orig_filename):
            raise Refused(f"{quoted(entry.orig_filename)} in the zip is not a plain relative path of at most {MAX_NAME_LENGTH} characters")
        if entry.compress_type != zipfile.ZIP_STORED or entry.compress_size != entry.file_size:
            raise Refused(f"{entry.filename} in the zip is compressed")
    # Several entries may point to the same bytes, so their sizes still have to be added up.
    if sum(entry.file_size for entry in entries) > limit:
        raise Refused("the files in the zip are larger than the zip")
