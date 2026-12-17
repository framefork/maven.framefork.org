import struct
import tracemalloc
import unittest
import zipfile
import zlib
from io import BytesIO

import support
import archive
from refused import Refused

FILES = {"a/x.jar": b"one", "a/x.pom": b"two"}
MIB = 1024 * 1024
FORM = "the zip is not in the form that the release workflow makes"


def compressed(files, method=zipfile.ZIP_DEFLATED):
    output = BytesIO()
    with zipfile.ZipFile(output, "w", method) as target:
        for path, content in files.items():
            target.writestr(path, content)
    return output.getvalue()


def with_declared_size(data, size):
    """Changes the uncompressed size in the local header and in the table of contents of a zip with one file."""
    table = data.rindex(b"PK\1\2")
    data = bytearray(data)
    data[22:26] = data[table + 24:table + 28] = struct.pack("<L", size)
    return bytes(data)


class ArchiveTest(unittest.TestCase):
    def refuses(self, data, message):
        with self.assertRaisesRegex(Refused, message):
            archive.read(data)

    def test_reads_every_file(self):
        self.assertEqual(archive.read(support.zip_of(FILES)), FILES)

    def test_names(self):
        for name in ["/etc/x.jar", "../x.jar", "a/../../x.jar", "a/./x.jar", "a//x.jar", "a\\..\\x.jar", "ä.jar", "a/x\n::error::x.jar", "a/ x.jar", "a/.x.jar", "a/", ""]:
            with self.subTest(name):
                self.refuses(support.zip_of([(name, b"")]), "is not a plain relative path")

    def test_name_with_a_null_character(self):
        self.refuses(support.zip_of({"a/x.jar#.txt": b""}).replace(b"#", b"\0"), "is not a plain relative path")

    def test_name_twice(self):
        with self.assertWarns(UserWarning):
            data = support.zip_of([("a/x.jar", b"one"), ("a/x.jar", b"two")])
        self.refuses(data, FORM)

    def test_special_files(self):
        for what, mode in {"link": 0o120777, "directory": 0o040755, "pipe": 0o010644, "device": 0o020644}.items():
            with self.subTest(what):
                output = BytesIO()
                with zipfile.ZipFile(output, "w") as target:
                    target.writestr(support.entry("a/x.jar", mode), "/etc/passwd")
                self.refuses(output.getvalue(), FORM)

    def test_compressed(self):
        for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            self.refuses(compressed(FILES, method), "a/x.jar in the zip is compressed")

    def test_compressed_to_the_same_size(self):
        data = compressed({"a/x.jar": b"x" * 1000})
        table = data.rindex(b"PK\1\2")
        self.refuses(with_declared_size(data, struct.unpack("<L", data[table + 20:table + 24])[0]), "compressed")

    def test_size_smaller_than_the_content(self):
        data = with_declared_size(support.zip_of({"a/x.jar": b"one, and more"}), 3)
        checksum = struct.pack("<L", zlib.crc32(b"one, and more"))
        self.refuses(data.replace(checksum, struct.pack("<L", zlib.crc32(b"one"))), "compressed")

    def test_attributes(self):
        for attribute, value in {"extra": b"\1\0\0\0", "comment": b"x"}.items():
            with self.subTest(attribute):
                output, info = BytesIO(), support.entry("a/x.jar")
                setattr(info, attribute, value)
                with zipfile.ZipFile(output, "w") as target:
                    target.writestr(info, b"x" * 100)
                self.refuses(output.getvalue(), FORM)
        encrypted = bytearray(support.zip_of({"a/x.jar": b"x"}))
        encrypted[encrypted.rindex(b"PK\1\2") + 8] |= 1
        self.refuses(bytes(encrypted), "the zip is damaged.*encrypted")

    def test_damaged(self):
        good = support.zip_of(FILES)
        self.refuses(b"", "not a complete zip")
        self.refuses(b"<html>" + b" " * 100, "not a complete zip")
        self.refuses(good[:-1], "not a complete zip")
        self.refuses(good[:len(good) // 2], "not a complete zip")
        self.refuses(good.replace(b"one", b"oNe", 1), "the zip is damaged.*CRC")
        self.refuses(good.replace(b"a/x.jar", b"a/y.jar", 1), "the zip is damaged.*differ")

    def test_additional_data(self):
        good = support.zip_of(FILES)
        self.refuses(b"#!/bin/sh\n" + good, FORM)
        self.refuses(good + b"x", "not a complete zip")

    def test_every_changed_byte_is_refused(self):
        good = support.zip_of(FILES)
        for position in range(len(good)):
            changed = bytearray(good)
            changed[position] ^= 0xFF
            with self.subTest(position), self.assertRaises(Refused):
                archive.read(bytes(changed))

    def test_other_order(self):
        self.refuses(support.zip_of(reversed(FILES.items())), FORM)

    def test_content_that_other_programs_would_find(self):
        """Files that are not in the table of contents, before the first file, between two, and after the last one."""
        first, second = support.zip_of({"a/x.jar": b"one"}), support.zip_of({"a/x.pom": b"two"})
        hidden = support.zip_of({"a/x.jar": b"bad"})
        (first, first_entry), (second, second_entry), (hidden, _) = [(data[:data.rindex(b"PK\1\2")], data[data.rindex(b"PK\1\2"):-22]) for data in (first, second, hidden)]
        for position, parts in {"nothing": (first, second), "before": (hidden, first, second), "between": (first, hidden, second), "after": (first, second, hidden)}.items():
            with self.subTest(position):
                body = b"".join(parts)
                table = b"".join(entry[:42] + struct.pack("<L", body.index(part)) + entry[46:] for entry, part in ((first_entry, first), (second_entry, second)))
                data = body + table + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 2, 2, len(table), len(body), 0)
                if position == "nothing":
                    self.assertEqual(archive.read(data), FILES)
                else:
                    self.refuses(data, FORM)

    def test_long_name(self):
        self.assertEqual(len(archive.read(support.zip_of({"a" * 400: b""}))), 1)
        with self.assertRaises(Refused) as refused:
            archive.read(support.zip_of({"a" * 60_000: b""}))
        self.assertLess(len(str(refused.exception)), 400)

    def test_too_many_files(self):
        self.assertEqual(len(archive.read(support.zip_of({f"f{i}": b"" for i in range(archive.MAX_FILES)}))), archive.MAX_FILES)
        self.refuses(support.zip_of({f"f{i}": b"" for i in range(archive.MAX_FILES + 1)}), "the zip has 1024 files, the limit is 1023")

    def peak(self, data, message):
        """The most memory in MiB that reading the zip takes beside the zip itself."""
        tracemalloc.start()
        try:
            self.refuses(data, message)
            return tracemalloc.get_traced_memory()[1] / MIB
        finally:
            tracemalloc.stop()

    def test_memory(self):
        zeros = b"\0" * 300 * MIB
        bomb = compressed({"a/x.jar": zeros})
        self.assertLess(len(bomb), MIB)
        self.assertLess(self.peak(bomb, "compressed"), 1)
        self.assertLess(self.peak(with_declared_size(bomb, 1000), "compressed"), 1)
        self.assertLess(self.peak(zeros, "the limit is 104857600"), 1)

    def test_memory_of_the_table_of_contents(self):
        entry = support.zip_of({"a": b""})
        table = entry[entry.rindex(b"PK\1\2"):-22]
        for count, message in {800_000: "the table of contents of the zip has", archive.MAX_DIRECTORY_BYTES // len(table): "files, the limit is"}.items():
            with self.subTest(count):
                data = table * count + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 1, 1, count * len(table), 0, 0)
                self.assertLess(self.peak(data, message), 25)

    def test_zip64_cannot_hide_a_larger_table_of_contents(self):
        entry = support.zip_of({"a": b""})
        table = entry[entry.rindex(b"PK\1\2"):-22]
        count, size = 800_000, 800_000 * len(table)
        zip64 = struct.pack("<4sQ2H2L4Q", b"PK\6\6", 44, 45, 45, 0, 0, count, count, size, 0) + struct.pack("<4sLQL", b"PK\6\7", 0, size, 1)
        data = table * count + zip64 + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 1, 1, len(table), 0, 0)
        self.assertLess(self.peak(data, "in the Zip64 format"), 1)

    def test_entries_that_share_their_bytes(self):
        content = b"x" * MIB
        single = support.zip_of({"a": content})
        start = single.rindex(b"PK\1\2")
        table = single[start:-22]
        both = table + table.replace(b"a", b"b")
        data = single[:start] + both + struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 2, 2, len(both), start, 0)
        self.refuses(data, "larger than the zip")


if __name__ == "__main__":
    unittest.main()
