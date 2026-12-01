from __future__ import annotations

import base64
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager.archive import ARCHIVE_KIND, emit_json_line, read_json_lines
from flat_packager.inspect import inspect_data
from flat_packager.pack import _prepare_source, build_archive
from flat_packager.unpack import _load_and_validate_archive, restore_archive
from flat_packager.unpack import main as unpack_main


def file_record(path: str, content: bytes) -> dict[str, object]:
    return {
        "type": "file",
        "path": path,
        "mode": 0o644,
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "encoding": "base64",
        "content": base64.b64encode(content).decode("ascii"),
    }


def symlink_record(path: str, target: str) -> dict[str, object]:
    return {
        "type": "symlink",
        "path": path,
        "mode": 0o777,
        "target": target,
    }


def write_archive(path: Path, records: list[dict[str, object]], version: int = 1) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        emit_json_line(handle, {"type": ARCHIVE_KIND, "version": version})
        for record in records:
            emit_json_line(handle, record)
        emit_json_line(
            handle,
            {
                "type": "end",
                "entries": len(records),
                "files": sum(1 for record in records if record["type"] == "file"),
            },
        )


class RoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def test_archive_round_trips_files_directories_binary_and_symlink(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        restored = self.work_dir / "restored"

        (source / "nested" / "deeper").mkdir(parents=True)
        (source / "empty-dir").mkdir()
        (source / "README.md").write_text("# Demo\nhello\n", encoding="utf-8")
        (source / "nested" / "note.txt").write_text("nested text\n", encoding="utf-8")
        (source / "nested" / "deeper" / "data.bin").write_bytes(bytes(range(256)))

        symlink_created = False
        try:
            os.symlink("../README.md", source / "nested" / "readme-link")
            symlink_created = True
        except OSError:
            pass

        entries, files = build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            text_encoding="base64",
            respect_gitignore=False,
        )

        restored_entries, restored_files = restore_archive(
            archive_path=archive,
            output_dir=restored,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )

        self.assertEqual(restored_entries, entries)
        self.assertEqual(restored_files, files)
        self.assertEqual((restored / "README.md").read_text(encoding="utf-8"), "# Demo\nhello\n")
        self.assertEqual(
            (restored / "nested" / "deeper" / "data.bin").read_bytes(),
            bytes(range(256)),
        )
        self.assertTrue((restored / "empty-dir").is_dir())
        if symlink_created:
            self.assertEqual(os.readlink(restored / "nested" / "readme-link"), "../README.md")

    def test_chunked_v2_archive_uses_chunk_records_and_round_trips(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        restored = self.work_dir / "restored"
        source.mkdir()
        (source / "large-ish.txt").write_bytes(b"abcdefghij")

        entries, files = build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            chunk_size=4,
            text_encoding="base64",
            respect_gitignore=False,
        )

        records = [record for _line, record in read_json_lines(archive)]
        self.assertEqual(records[0]["version"], 2)
        self.assertEqual(records[1]["encoding"], "base64-chunks")
        self.assertEqual(records[1]["chunks"], 3)
        self.assertEqual(sum(1 for record in records if record["type"] == "chunk"), 3)

        restored_entries, restored_files = restore_archive(
            archive_path=archive,
            output_dir=restored,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )

        self.assertEqual(restored_entries, entries)
        self.assertEqual(restored_files, files)
        self.assertEqual((restored / "large-ish.txt").read_bytes(), b"abcdefghij")

    def test_gzip_archive_inspects_and_restores(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt.gz"
        restored = self.work_dir / "restored"
        source.mkdir()
        (source / "file.txt").write_text("compressed\n", encoding="utf-8")

        build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            chunk_size=3,
            compression="gzip",
            text_encoding="base64",
            respect_gitignore=False,
        )

        manifest = _load_and_validate_archive(archive)
        data = inspect_data(archive, manifest)
        self.assertEqual(data["compression"], "gzip")
        self.assertEqual(data["version"], 2)
        self.assertEqual(data["files"], 1)
        self.assertEqual(data["chunks"], 4)

        restore_archive(
            archive_path=archive,
            output_dir=restored,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )
        self.assertEqual((restored / "file.txt").read_text(encoding="utf-8"), "compressed\n")

    def test_verify_only_checks_archive_without_writing_output(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        output = self.work_dir / "verify-target"

        source.mkdir()
        (source / "file.txt").write_text("content\n", encoding="utf-8")

        build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            text_encoding="base64",
            respect_gitignore=False,
        )

        entries, files = restore_archive(
            archive_path=archive,
            output_dir=output,
            overwrite=False,
            verify_only=True,
            no_symlinks=False,
        )

        self.assertEqual(entries, 1)
        self.assertEqual(files, 1)
        self.assertFalse(output.exists())

    def test_invalid_archive_does_not_partially_restore(self) -> None:
        archive = self.work_dir / "bad.flat.txt"
        output = self.work_dir / "output"
        bad_record = file_record("bad.txt", b"bad\n")
        bad_record["sha256"] = "wrong"
        write_archive(archive, [file_record("ok.txt", b"ok\n"), bad_record])

        with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )

        self.assertFalse(output.exists())

    def test_invalid_archive_does_not_replace_existing_output(self) -> None:
        archive = self.work_dir / "bad.flat.txt"
        output = self.work_dir / "output"
        output.mkdir()
        (output / "keep.txt").write_text("keep\n", encoding="utf-8")
        bad_record = file_record("bad.txt", b"bad\n")
        bad_record["sha256"] = "wrong"
        write_archive(archive, [bad_record])

        with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=True,
                verify_only=False,
                no_symlinks=False,
            )

        self.assertEqual((output / "keep.txt").read_text(encoding="utf-8"), "keep\n")

    def test_existing_symlink_parent_cannot_redirect_restore(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        output = self.work_dir / "output"
        outside = self.work_dir / "outside"
        output.mkdir()
        outside.mkdir()
        try:
            os.symlink(outside, output / "link")
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        write_archive(archive, [file_record("link/owned.txt", b"owned\n")])

        restore_archive(
            archive_path=archive,
            output_dir=output,
            overwrite=True,
            verify_only=False,
            no_symlinks=False,
        )

        self.assertFalse((outside / "owned.txt").exists())
        self.assertTrue((output / "link").is_dir())
        self.assertEqual((output / "link" / "owned.txt").read_text(encoding="utf-8"), "owned\n")

    def restore_expecting_error(self, archive: Path, pattern: str) -> Path:
        output = self.work_dir / "output"
        with self.assertRaisesRegex(ValueError, pattern):
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )
        self.assertFalse(output.exists())
        return output

    def make_outside_dir(self) -> Path:
        outside = self.work_dir / "outside"
        outside.mkdir()
        return outside

    def test_archive_symlink_ancestor_is_rejected(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        outside = self.make_outside_dir()
        write_archive(
            archive,
            [
                symlink_record("link", str(outside)),
                file_record("link/owned.txt", b"owned\n"),
            ],
        )

        self.restore_expecting_error(archive, "nested under archived symlink")
        self.assertEqual(list(outside.iterdir()), [])

    def test_chunked_file_under_archive_symlink_does_not_escape(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        outside = self.make_outside_dir()
        content = b"owned\n"
        with archive.open("w", encoding="utf-8", newline="\n") as handle:
            emit_json_line(handle, {"type": ARCHIVE_KIND, "version": 2})
            emit_json_line(handle, symlink_record("link", str(outside)))
            emit_json_line(
                handle,
                {
                    "type": "file",
                    "path": "link/owned.txt",
                    "mode": 0o644,
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "encoding": "base64-chunks",
                    "chunks": 1,
                },
            )
            emit_json_line(
                handle,
                {
                    "type": "chunk",
                    "path": "link/owned.txt",
                    "index": 0,
                    "size": len(content),
                    "content": base64.b64encode(content).decode("ascii"),
                },
            )
            emit_json_line(handle, {"type": "end", "entries": 2, "files": 1})

        self.restore_expecting_error(archive, "nested under archived symlink")
        self.assertEqual(list(outside.iterdir()), [])

    def test_dir_under_archive_symlink_does_not_escape(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        outside = self.make_outside_dir()
        write_archive(
            archive,
            [
                symlink_record("link", str(outside)),
                {"type": "dir", "path": "link/created", "mode": 0o755},
            ],
        )

        self.restore_expecting_error(archive, "nested under archived symlink")
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlink_replacing_populated_directory_is_rejected(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        outside = self.make_outside_dir()
        write_archive(
            archive,
            [
                file_record("dir/a.txt", b"a\n"),
                symlink_record("dir", str(outside)),
            ],
        )

        self.restore_expecting_error(archive, "replaces a parent directory")
        self.assertEqual(list(outside.iterdir()), [])

    def test_case_variant_of_symlink_cannot_redirect_restore(self) -> None:
        # On case-insensitive filesystems "Link" and "link" are the same entry.
        # The restore must refuse rather than write through the symlink; on
        # case-sensitive filesystems the archive is simply valid.
        archive = self.work_dir / "archive.flat.txt"
        outside = self.make_outside_dir()
        output = self.work_dir / "output"
        write_archive(
            archive,
            [
                symlink_record("Link", str(outside)),
                file_record("link/owned.txt", b"owned\n"),
            ],
        )

        try:
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )
        except ValueError as exc:
            self.assertIn("refusing to write through symlink", str(exc))
            self.assertFalse(output.exists())
        else:
            self.assertEqual((output / "link" / "owned.txt").read_bytes(), b"owned\n")
        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "Windows has no POSIX permission bits")
    def test_special_mode_bits_are_stripped_by_default(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        output = self.work_dir / "output"
        record = file_record("run.sh", b"#!/bin/sh\n")
        record["mode"] = 0o6755
        write_archive(archive, [record])

        restore_archive(
            archive_path=archive,
            output_dir=output,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )

        self.assertEqual(stat.S_IMODE((output / "run.sh").stat().st_mode), 0o755)

    @unittest.skipIf(os.name == "nt", "sticky bit is POSIX-only")
    def test_preserve_special_bits_opt_in(self) -> None:
        # The sticky bit on a directory is settable by its owner on Linux and
        # macOS, unlike setuid/setgid which the OS may silently clear.
        archive = self.work_dir / "archive.flat.txt"
        write_archive(archive, [{"type": "dir", "path": "shared", "mode": 0o1777}])

        for preserve, expected in ((False, 0o777), (True, 0o1777)):
            output = self.work_dir / f"output-{preserve}"
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
                preserve_special_bits=preserve,
            )
            self.assertEqual(stat.S_IMODE((output / "shared").stat().st_mode), expected)

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs an unprivileged POSIX user")
    def test_preserved_setuid_survives_file_content_flush(self) -> None:
        # Linux and macOS clear setuid when an unprivileged process writes to
        # a file, so the content must be flushed before the mode is applied.
        content = b"#!/bin/sh\necho hi\n"
        inline = file_record("inline.sh", content)
        inline["mode"] = 0o4755
        chunked: dict[str, object] = {
            "type": "file",
            "path": "chunked.sh",
            "mode": 0o4755,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "encoding": "base64-chunks",
            "chunks": 1,
        }
        chunk = {
            "type": "chunk",
            "path": "chunked.sh",
            "index": 0,
            "size": len(content),
            "content": base64.b64encode(content).decode("ascii"),
        }
        archive = self.work_dir / "archive.flat.txt"
        with archive.open("w", encoding="utf-8", newline="\n") as handle:
            emit_json_line(handle, {"type": ARCHIVE_KIND, "version": 2})
            for record in (inline, chunked, chunk):
                emit_json_line(handle, record)
            emit_json_line(handle, {"type": "end", "entries": 2, "files": 2})

        output = self.work_dir / "output"
        restore_archive(
            archive_path=archive,
            output_dir=output,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
            preserve_special_bits=True,
        )
        for name in ("inline.sh", "chunked.sh"):
            self.assertEqual((output / name).read_bytes(), content)
            self.assertEqual(stat.S_IMODE((output / name).stat().st_mode), 0o4755, name)

    def test_invalid_utf8_text_content_is_a_clean_error(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        write_archive(
            archive,
            [
                {
                    "type": "file",
                    "path": "x.txt",
                    "mode": 0o644,
                    "size": 1,
                    "sha256": "0" * 64,
                    "encoding": "utf8",
                    "content": "\ud800",
                }
            ],
        )

        with self.assertRaisesRegex(ValueError, "line 2: x.txt: content is not valid UTF-8"):
            _load_and_validate_archive(archive)

    def test_non_empty_output_without_overwrite_raises_file_exists_error(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        output = self.work_dir / "output"
        source.mkdir()
        (source / "file.txt").write_text("content\n", encoding="utf-8")
        output.mkdir()
        (output / "existing.txt").write_text("keep\n", encoding="utf-8")

        build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            text_encoding="base64",
            respect_gitignore=False,
        )

        with self.assertRaisesRegex(FileExistsError, "not empty"):
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )

        self.assertEqual((output / "existing.txt").read_text(encoding="utf-8"), "keep\n")

    def test_unpack_cli_reports_non_empty_output_error(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        output = self.work_dir / "output"
        source.mkdir()
        (source / "file.txt").write_text("content\n", encoding="utf-8")
        output.mkdir()
        (output / "existing.txt").write_text("keep\n", encoding="utf-8")

        build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            text_encoding="base64",
            respect_gitignore=False,
        )

        with patch.object(sys, "argv", ["flat-unpack", str(archive), str(output)]):
            exit_code = unpack_main()

        self.assertEqual(exit_code, 1)

    def test_no_symlinks_restores_symlink_as_text_file(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        restored = self.work_dir / "restored"
        source.mkdir()
        (source / "file.txt").write_text("content\n", encoding="utf-8")

        symlink_created = False
        try:
            os.symlink("file.txt", source / "link")
            symlink_created = True
        except OSError:
            pass

        build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            text_encoding="base64",
            respect_gitignore=False,
        )

        restore_archive(
            archive_path=archive,
            output_dir=restored,
            overwrite=False,
            verify_only=False,
            no_symlinks=True,
        )

        if symlink_created:
            self.assertTrue((restored / "link").is_file())
            self.assertEqual((restored / "link").read_text(encoding="utf-8"), "file.txt\n")
        else:
            self.assertFalse((restored / "link").exists())

    def test_chunk_path_mismatch_is_rejected(self) -> None:
        archive = self.work_dir / "bad.flat.txt"
        output = self.work_dir / "output"
        content = b"abcd"
        header = {"type": ARCHIVE_KIND, "version": 2}
        file_meta = {
            "type": "file",
            "path": "data.bin",
            "mode": 0o644,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "encoding": "base64-chunks",
            "chunks": 1,
        }
        chunk = {
            "type": "chunk",
            "path": "other.bin",
            "index": 0,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "content": base64.b64encode(content).decode("ascii"),
        }

        with archive.open("w", encoding="utf-8", newline="\n") as handle:
            emit_json_line(handle, header)
            emit_json_line(handle, file_meta)
            emit_json_line(handle, chunk)
            emit_json_line(handle, {"type": "end", "entries": 1, "files": 1})

        with self.assertRaisesRegex(ValueError, "does not match open file"):
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )

        self.assertFalse(output.exists())

    def test_auto_text_encoding_stores_source_as_readable_utf8(self) -> None:
        source = self.work_dir / "source"
        archive = self.work_dir / "repo.flat.txt"
        restored = self.work_dir / "restored"
        source.mkdir()
        (source / "hello.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (source / "data.bin").write_bytes(bytes(range(256)))

        build_archive(
            root=source,
            output_path=archive,
            source_label=str(source),
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            max_file_bytes=None,
            text_encoding="auto",
            respect_gitignore=False,
        )

        archive_text = archive.read_text(encoding="utf-8")
        self.assertIn('"encoding":"utf8"', archive_text)
        self.assertIn("def greet():", archive_text)
        self.assertIn('"encoding":"base64-chunks"', archive_text)

        restore_archive(
            archive_path=archive,
            output_dir=restored,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )
        self.assertEqual(
            (restored / "hello.py").read_text(encoding="utf-8"),
            "def greet():\n    return 'hi'\n",
        )
        self.assertEqual((restored / "data.bin").read_bytes(), bytes(range(256)))

    def test_remote_clone_options_are_passed_to_git(self) -> None:
        with patch("flat_packager.pack.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            _clone_path, temp_dir = _prepare_source(
                "gh:owner/repo",
                branch="release",
                recurse_submodules=True,
                shallow=False,
            )

        self.addCleanup(shutil.rmtree, temp_dir, ignore_errors=True)
        self.assertIsNotNone(temp_dir)
        self.assertEqual(
            run.call_args.args[0],
            [
                "git",
                "clone",
                "--branch",
                "release",
                "--recurse-submodules",
                "--",
                "https://github.com/owner/repo.git",
                str(Path(temp_dir) / "repo"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
