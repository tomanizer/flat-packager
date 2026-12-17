"""Restore, verify and inspect on damaged or hostile archives, and --overwrite safety."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager import inspect as inspect_cli
from flat_packager import pack as pack_cli
from flat_packager import unpack as unpack_cli
from flat_packager import verify as verify_cli
from flat_packager.pack import build_archive
from flat_packager.unpack import replace_output_with_staging, restore_archive

Records = list[dict[str, Any]]


def run_cli(module: Any, *argv: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", ["prog", *argv]):
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = module.main()
    return code, stdout.getvalue(), stderr.getvalue()


class ArchiveTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-errors-"))
        self.addCleanup(shutil.rmtree, self.work_dir, ignore_errors=True)
        self.source = self.work_dir / "src"
        (self.source / "d").mkdir(parents=True)
        (self.source / "a.txt").write_text("hello\n", encoding="utf-8")
        (self.source / "big.bin").write_bytes(bytes(range(256)) * 11 + bytes(184))
        (self.source / "d" / "x.txt").write_text("x\n", encoding="utf-8")
        self.archive = self.work_dir / "a.jsonl"
        self.output = self.work_dir / "out"

    def pack(self, archive: Path | None = None, **kwargs: Any) -> Path:
        archive = archive or self.archive
        options: dict[str, Any] = {
            "source_label": "src",
            "text_encoding": "auto",
            "respect_gitignore": False,
            "chunk_size": 1024,
        }
        options.update(kwargs)
        build_archive(root=self.source, output_path=archive, **options)
        return archive

    def records(self) -> Records:
        lines = self.pack().read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def write(self, records: Records) -> Path:
        text = "".join(json.dumps(record) + "\n" for record in records)
        self.archive.write_text(text, encoding="utf-8")
        return self.archive

    def restore(self, **kwargs: Any) -> tuple[int, int]:
        options: dict[str, Any] = {"overwrite": False, "verify_only": False, "no_symlinks": False}
        options.update(kwargs)
        return restore_archive(archive_path=self.archive, output_dir=self.output, **options)

    def assert_nothing_restored(self) -> None:
        self.assertFalse(self.output.exists())
        leftovers = [p.name for p in self.work_dir.iterdir() if p.name.startswith(".out.")]
        self.assertEqual(leftovers, [])


def chunks_of(records: Records, path: str) -> list[dict[str, Any]]:
    return [r for r in records if r["type"] == "chunk" and r["path"] == path]


def by_path(records: Records, path: str) -> dict[str, Any]:
    return next(r for r in records if r.get("path") == path and r["type"] != "chunk")


def end_of(records: Records) -> dict[str, Any]:
    return records[-1]


def drop_last_chunk(records: Records) -> None:
    records.remove(chunks_of(records, "big.bin")[-1])


def insert_after_header(record: dict[str, Any]) -> Callable[[Records], None]:
    return lambda records: records.insert(1, record)


MUTATIONS: dict[str, tuple[Callable[[Records], Any], str]] = {
    "backslash in path": (
        lambda r: by_path(r, "a.txt").update(path=r"bad\name.txt"),
        "unsupported backslash",
    ),
    "missing end": (lambda r: r.pop(), "missing end record"),
    "data after end": (
        lambda r: r.append({"type": "dir", "path": "late"}),
        "data after end record",
    ),
    "entries mismatch": (
        lambda r: end_of(r).update(entries=99),
        "entry count mismatch: expected 99",
    ),
    "files mismatch": (lambda r: end_of(r).update(files=99), "file count mismatch"),
    "dirs mismatch": (lambda r: end_of(r).update(dirs=99), "dirs count mismatch"),
    "chunks mismatch": (lambda r: end_of(r).update(chunks=99), "chunks count mismatch"),
    "symlinks mismatch": (lambda r: end_of(r).update(symlinks=99), "symlinks count mismatch"),
    "bytes mismatch": (lambda r: end_of(r).update(bytes=1), "bytes count mismatch"),
    "entries not a number": (
        lambda r: end_of(r).update(entries="5"),
        "invalid entries count",
    ),
    "files not a number": (lambda r: end_of(r).pop("files"), "invalid files count"),
    "chunk index mismatch": (
        lambda r: chunks_of(r, "big.bin")[1].update(index=2),
        "chunk index mismatch, expected 1",
    ),
    "chunk sha256 mismatch": (
        lambda r: chunks_of(r, "big.bin")[0].update(sha256="0" * 64),
        "chunk sha256 mismatch",
    ),
    "invalid chunk size": (
        lambda r: chunks_of(r, "big.bin")[0].update(size="1024"),
        "invalid chunk size '1024'",
    ),
    "chunk size mismatch": (
        lambda r: chunks_of(r, "big.bin")[0].update(size=1),
        "chunk size mismatch",
    ),
    "file sha256 mismatch": (
        lambda r: by_path(r, "big.bin").update(sha256="0" * 64),
        "big.bin: sha256 mismatch",
    ),
    "file size mismatch": (
        lambda r: by_path(r, "big.bin").update(size=2999),
        "big.bin: size mismatch",
    ),
    "inline sha256 mismatch": (
        lambda r: by_path(r, "a.txt").update(sha256="0" * 64),
        "a.txt",
    ),
    "unknown record type": (
        insert_after_header({"type": "mystery", "path": "m"}),
        "unknown record type 'mystery'",
    ),
    "chunk without a file": (
        insert_after_header({"type": "chunk", "path": "a.txt", "index": 0}),
        "chunk record is not attached to a file",
    ),
    "chunk path mismatch": (
        lambda r: chunks_of(r, "big.bin")[1].update(path="other"),
        "does not match open file",
    ),
    "incomplete chunk stream": (drop_last_chunk, "big.bin: incomplete chunk stream"),
    "unsupported file encoding": (
        lambda r: by_path(r, "a.txt").update(encoding="rot13"),
        "unsupported file encoding 'rot13'",
    ),
    "not an archive": (lambda r: r[0].update(type="something-else"), "not a repo-flat-archive"),
    "unsupported version": (lambda r: r[0].update(version=9), "unsupported archive version 9"),
    "duplicate path": (
        insert_after_header({"type": "dir", "path": "d"}),
        "d: duplicate archive path",
    ),
}


class DamagedArchiveTests(ArchiveTestCase):
    def test_each_damage_is_reported_and_nothing_is_restored(self) -> None:
        for name, (mutate, message) in MUTATIONS.items():
            with self.subTest(name):
                records = self.records()
                mutate(records)
                self.write(records)
                with self.assertRaisesRegex(ValueError, message):
                    self.restore()
                self.assert_nothing_restored()
                with self.assertRaisesRegex(ValueError, message):
                    self.restore(verify_only=True)

    def test_chunk_record_in_version_1_archive(self) -> None:
        lines = self.pack(format_version=1).read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
        records.insert(1, {"type": "chunk", "path": "a.txt", "index": 0})
        self.write(records)
        with self.assertRaisesRegex(ValueError, "chunk records require archive version 2"):
            self.restore()
        self.assert_nothing_restored()

    def test_empty_archive(self) -> None:
        self.archive.write_text("\n\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "archive is empty"):
            self.restore()
        self.assert_nothing_restored()

    def test_failed_overwrite_leaves_existing_output_untouched(self) -> None:
        self.output.mkdir()
        (self.output / "keep.txt").write_text("keep\n", encoding="utf-8")
        records = self.records()
        drop_last_chunk(records)
        self.write(records)
        with self.assertRaisesRegex(ValueError, "incomplete chunk stream"):
            self.restore(overwrite=True)
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["keep.txt"])
        self.assertEqual(sorted(p.name for p in self.work_dir.iterdir()), ["a.jsonl", "out", "src"])

    def test_verify_cli_reports_damage_without_traceback(self) -> None:
        records = self.records()
        end_of(records).update(entries=99)
        self.write(records)
        code, _out, err = run_cli(verify_cli, str(self.archive))
        self.assertEqual(code, 1)
        self.assertIn("entry count mismatch", err)
        self.assertNotIn("Traceback", err)


class CompressedArchiveTests(ArchiveTestCase):
    def damaged_gzip_archives(self) -> dict[str, bytes]:
        data = self.pack(self.work_dir / "a.jsonl.gz").read_bytes()
        return {
            "truncated": data[: len(data) // 2],
            "corrupt": data[:20] + bytes(64) + data[84:],
            "bad header": b"\x1f\x8b" + b"\xff" * 40,
        }

    def test_damaged_gzip_is_a_clean_error(self) -> None:
        for name, data in self.damaged_gzip_archives().items():
            with self.subTest(name):
                self.archive.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "truncated or corrupt"):
                    self.restore()
                self.assert_nothing_restored()
                for module, argv in (
                    (verify_cli, [str(self.archive)]),
                    (inspect_cli, [str(self.archive)]),
                    (unpack_cli, [str(self.archive), str(self.output)]),
                ):
                    code, _out, err = run_cli(module, *argv)
                    self.assertEqual(code, 1, module.__name__)
                    self.assertIn("truncated or corrupt", err, module.__name__)
                    self.assertNotIn("Traceback", err, module.__name__)

    def test_intact_gzip_still_restores(self) -> None:
        archive = self.pack(self.work_dir / "a.jsonl.gz")
        restore_archive(archive_path=archive, output_dir=self.output)
        self.assertEqual((self.output / "a.txt").read_text(encoding="utf-8"), "hello\n")


class HostileTextTests(ArchiveTestCase):
    ESCAPE = "\x1b]0;owned\x07\x1b[2J"

    def hostile_archive(self) -> Path:
        records = self.records()
        records[0]["source"] = f"src{self.ESCAPE}"
        records[0]["root_name"] = f"root\r{self.ESCAPE}"
        records[0]["created_at"] = f"now{self.ESCAPE}"
        by_path(records, "a.txt")["path"] = f"a{self.ESCAPE}.txt"
        records.insert(
            -1, {"type": "symlink", "path": f"l{self.ESCAPE}", "target": f"t\n{self.ESCAPE}"}
        )
        end_of(records).update(symlinks=1, entries=end_of(records)["entries"] + 1)
        return self.write(records)

    @unittest.skipIf(os.name == "nt", "Windows rejects control characters in archive paths")
    def test_inspect_escapes_archive_text(self) -> None:
        self.hostile_archive()
        code, out, err = run_cli(inspect_cli, str(self.archive))
        self.assertEqual(code, 0, err)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertNotIn("\r", out)
        for line in ("Source: src\\x1b]0;owned", "Root: root\\x0d", "Created: now\\x1b"):
            self.assertIn(line, out)
        self.assertIn("a\\x1b]0;owned\\x07\\x1b[2J.txt", out)
        self.assertIn("l\\x1b]0;owned\\x07\\x1b[2J -> t\\x0a\\x1b", out)

    @unittest.skipIf(os.name == "nt", "Windows rejects control characters in archive paths")
    def test_inspect_json_keeps_exact_values(self) -> None:
        self.hostile_archive()
        code, out, _err = run_cli(inspect_cli, str(self.archive), "--json")
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        data = json.loads(out)
        self.assertEqual(data["source"], f"src{self.ESCAPE}")

    def test_error_messages_escape_archive_paths(self) -> None:
        records = self.records()
        records.insert(1, {"type": "dir", "path": f"x{self.ESCAPE}"})
        records.insert(1, {"type": "dir", "path": f"x{self.ESCAPE}"})
        self.write(records)
        for module, argv in (
            (verify_cli, [str(self.archive)]),
            (inspect_cli, [str(self.archive)]),
            (unpack_cli, [str(self.archive), str(self.output)]),
        ):
            code, _out, err = run_cli(module, *argv)
            self.assertEqual(code, 1, module.__name__)
            # Windows already rejects the control character itself.
            self.assertRegex(err, "duplicate archive path|unsafe archive path on Windows")
            self.assertIn("x\\x1b]0;owned", err, module.__name__)
            self.assertNotIn("\x1b", err, module.__name__)


class OverwriteGuardTests(ArchiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.pack()
        self.home = self.work_dir / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "notes.txt").write_text("precious\n", encoding="utf-8")
        home_patch = patch("flat_packager.unpack.Path.home", return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        old_cwd = os.getcwd()
        os.chdir(self.home / "work")
        self.addCleanup(os.chdir, old_cwd)

    def overwrite(self, output_dir: Path, archive: Path | None = None) -> None:
        restore_archive(archive_path=archive or self.archive, output_dir=output_dir, overwrite=True)

    def test_home_and_its_parents_are_refused(self) -> None:
        for target in (self.home, self.work_dir):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "your home directory"):
                    self.overwrite(target)
        self.assertEqual((self.home / "notes.txt").read_text(encoding="utf-8"), "precious\n")

    def test_current_directory_and_its_parents_are_refused(self) -> None:
        cwd = self.home / "work" / "deep"
        cwd.mkdir()
        os.chdir(cwd)
        for target in (Path("."), Path(".."), cwd):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "current directory"):
                    self.overwrite(target)
        self.assertTrue(cwd.is_dir())

    def test_directory_holding_the_archive_is_refused(self) -> None:
        holder = self.work_dir / "holder"
        holder.mkdir()
        archive = holder / "a.jsonl"
        shutil.copy(self.archive, archive)
        with self.assertRaisesRegex(ValueError, "contains the archive"):
            self.overwrite(holder, archive)
        with self.assertRaisesRegex(ValueError, "contains the archive"):
            self.overwrite(archive, archive)
        self.assertEqual(archive.read_bytes(), self.archive.read_bytes())

    def test_case_variant_paths_are_refused_too(self) -> None:
        holder = self.work_dir / "holder"
        holder.mkdir()
        archive = holder / "a.jsonl"
        shutil.copy(self.archive, archive)
        variant = self.work_dir / "HOLDER"
        if not variant.exists():
            self.skipTest("case-sensitive file system")
        with self.assertRaisesRegex(ValueError, "contains the archive"):
            self.overwrite(variant, archive)
        with self.assertRaisesRegex(ValueError, "your home directory"):
            self.overwrite(self.work_dir / "HOME")
        self.assertTrue(archive.is_file())

    def test_other_directories_are_still_replaced(self) -> None:
        self.output.mkdir()
        (self.output / "old.txt").write_text("old\n", encoding="utf-8")
        self.overwrite(self.output)
        self.assertFalse((self.output / "old.txt").exists())
        self.assertTrue((self.output / "a.txt").is_file())

    @unittest.skipIf(os.name == "nt", "needs POSIX symlinks")
    def test_symlink_to_home_replaces_only_the_link(self) -> None:
        link = self.work_dir / "link"
        link.symlink_to(self.home, target_is_directory=True)
        self.overwrite(link)
        self.assertFalse(link.is_symlink())
        self.assertTrue((link / "a.txt").is_file())
        self.assertEqual((self.home / "notes.txt").read_text(encoding="utf-8"), "precious\n")

    def test_cli_refuses_and_help_says_it_deletes(self) -> None:
        code, _out, err = run_cli(unpack_cli, str(self.archive), ".", "--overwrite")
        self.assertEqual(code, 1)
        self.assertIn("refusing to overwrite", err)
        self.assertTrue((self.home / "work").is_dir())
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["flat-unpack", "--help"]), redirect_stdout(stdout):
            with self.assertRaises(SystemExit):
                unpack_cli.parse_args()
        self.assertIn("deleted, not merged", " ".join(stdout.getvalue().split()))

    @unittest.skipIf(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        "needs an unprivileged POSIX user",
    )
    def test_undeletable_old_output_does_not_fail_the_restore(self) -> None:
        locked = self.output / "locked"
        locked.mkdir(parents=True)
        (locked / "f.txt").write_text("f\n", encoding="utf-8")
        locked.chmod(0o555)
        stderr = io.StringIO()
        try:
            with redirect_stderr(stderr):
                self.overwrite(self.output)
        finally:
            for backup in self.work_dir.glob(".out.backup-*"):
                (backup / "locked").chmod(0o755)
        self.assertTrue((self.output / "a.txt").is_file())
        self.assertIn("could not delete the previous out", stderr.getvalue())

    def test_interrupted_swap_puts_the_old_output_back(self) -> None:
        self.output.mkdir()
        (self.output / "old.txt").write_text("old\n", encoding="utf-8")
        staging = self.work_dir / "staging"
        staging.mkdir()
        (staging / "new.txt").write_text("new\n", encoding="utf-8")
        real_rename = Path.rename
        calls: list[Path] = []

        def rename(path: Path, target: Any) -> Path:
            calls.append(path)
            if path == staging:
                raise KeyboardInterrupt
            return real_rename(path, target)

        with patch.object(Path, "rename", rename), self.assertRaises(KeyboardInterrupt):
            replace_output_with_staging(staging, self.output, overwrite=True)
        self.assertEqual([p.name for p in self.output.iterdir()], ["old.txt"])


class InterruptTests(unittest.TestCase):
    def test_ctrl_c_exits_130_without_traceback(self) -> None:
        cases = (
            (pack_cli, "flat_packager.pack._prepare_source", ["src", "out"]),
            (unpack_cli, "flat_packager.unpack.restore_archive", ["a", "out"]),
            (verify_cli, "flat_packager.verify._load_and_validate_archive", ["a"]),
            (inspect_cli, "flat_packager.inspect._load_and_validate_archive", ["a"]),
        )
        for module, target, argv in cases:
            with self.subTest(module.__name__), patch(target, side_effect=KeyboardInterrupt):
                code, _out, err = run_cli(module, *argv)
                self.assertEqual(code, 130)
                self.assertEqual(err, "interrupted\n")


if __name__ == "__main__":
    unittest.main()
