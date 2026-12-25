from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager._selection import is_excluded, safe_relative_path, select_paths
from flat_packager.archive import read_json_lines
from flat_packager.pack import (
    _prepare_source,
    build_archive,
    repo_name_from_source,
)
from flat_packager.unpack import restore_archive


def git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "protocol.file.allow=always",
            "-C",
            str(root),
            *args,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def add_conflict(root: Path, rel: str, stages: tuple[bytes, ...] = (b"1", b"2", b"3")) -> None:
    """Leave ``rel`` unmerged in the index of ``root``, once per stage."""
    entries = b""
    for stage in stages:
        oid = subprocess.run(
            ["git", "-C", str(root), "hash-object", "-w", "--stdin"],
            input=b"stage " + stage + b"\n",
            check=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        entries += b"100644 " + oid + b" " + stage + b"\t" + os.fsencode(rel) + b"\0"
    subprocess.run(
        ["git", "-C", str(root), "update-index", "-z", "--index-info"], input=entries, check=True
    )


def archive_paths(archive: Path) -> dict[str, str]:
    """Map archived path -> record type (excluding header, chunks and end)."""
    paths: dict[str, str] = {}
    for _line, record in read_json_lines(archive):
        if record.get("type") in {"file", "dir", "symlink"}:
            paths[record["path"]] = record["type"]
    return paths


def pack(root: Path, archive: Path, **kwargs) -> tuple[int, int]:
    options = {
        "source_label": str(root),
        "tracked_only": False,
        "include_git": False,
        "exclude_patterns": [],
        "max_file_bytes": None,
        "text_encoding": "base64",
        "respect_gitignore": False,
    }
    options.update(kwargs)
    return build_archive(root=root, output_path=archive, **options)


class PackTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-pack-test-"))
        self.source = self.work_dir / "source"
        self.source.mkdir()
        self.archive = self.work_dir / "out.flat.txt"

    def tearDown(self) -> None:
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def init_git_repo(self, root: Path | None = None) -> Path:
        root = root or self.source
        if shutil.which("git") is None:
            self.skipTest("git not available")
        git(root, "init", "-q")
        return root

    def restore(self) -> Path:
        output = self.work_dir / "restored"
        restore_archive(
            archive_path=self.archive,
            output_dir=output,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )
        return output


class TrackedOnlyTests(PackTestCase):
    def test_tracked_file_under_symlink_is_rejected_before_writing(self) -> None:
        from flat_packager.pack import main as pack_main

        self.init_git_repo()
        sub = self.source / "pkg" / "sub"
        sub.mkdir(parents=True)
        (sub / "item.txt").write_text("tracked\n")
        (self.source / "keep.txt").write_text("keep\n")
        git(self.source, "add", ".")
        outside = self.work_dir / "outside"
        sub.rename(outside)
        (outside / "item.txt").write_text("SYNTHETIC_OUTSIDE\n")
        try:
            sub.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"cannot create directory symlinks: {exc}")

        command = ["flat-pack", str(self.source), str(self.archive), "--tracked-only"]
        for options in (
            ["--format-version", "1"],
            ["--format-version", "2"],
            ["--output-format", "markdown"],
        ):
            with self.subTest(options=options):
                self.archive.write_bytes(b"previous")
                with (
                    patch.object(sys, "argv", [*command, *options]),
                    redirect_stderr(io.StringIO()) as stderr,
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(pack_main(), 1)
                self.assertIn("symlink: pkg/sub", stderr.getvalue())
                self.assertEqual(self.archive.read_bytes(), b"previous")

        # An explicitly tracked symlink remains a link when it is the leaf.
        (self.source / "link").symlink_to("keep.txt")
        git(self.source, "add", "link")
        pack(self.source, self.archive, tracked_only=True, exclude_patterns=["pkg/sub"])
        self.assertEqual(archive_paths(self.archive), {"keep.txt": "file", "link": "symlink"})

    def test_deleted_tracked_file_is_skipped_with_warning(self) -> None:
        self.init_git_repo()
        (self.source / "keep.txt").write_text("keep\n", encoding="utf-8")
        (self.source / "gone.txt").write_text("gone\n", encoding="utf-8")
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", "init")
        (self.source / "gone.txt").unlink()

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            pack(self.source, self.archive, tracked_only=True)

        paths = archive_paths(self.archive)
        self.assertIn("keep.txt", paths)
        self.assertNotIn("gone.txt", paths)
        self.assertIn("gone.txt", stderr.getvalue())
        self.restore()

    def test_submodule_contents_are_packed_with_tracked_only(self) -> None:
        sub_origin = self.work_dir / "sub-origin"
        sub_origin.mkdir()
        self.init_git_repo(sub_origin)
        (sub_origin / "lib.py").write_text("x = 1\n", encoding="utf-8")
        git(sub_origin, "add", ".")
        git(sub_origin, "commit", "-q", "-m", "sub")

        self.init_git_repo()
        (self.source / "main.py").write_text("y = 2\n", encoding="utf-8")
        git(self.source, "submodule", "add", "-q", str(sub_origin), "vendor/sub")
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", "init")

        pack(self.source, self.archive, tracked_only=True)

        paths = archive_paths(self.archive)
        self.assertEqual(paths.get("vendor/sub/lib.py"), "file")
        self.assertEqual(paths.get("main.py"), "file")
        restored = self.restore()
        self.assertEqual((restored / "vendor" / "sub" / "lib.py").read_text(), "x = 1\n")

    def test_uninitialised_submodule_warns(self) -> None:
        sub_origin = self.work_dir / "sub-origin"
        sub_origin.mkdir()
        self.init_git_repo(sub_origin)
        (sub_origin / "lib.py").write_text("x = 1\n", encoding="utf-8")
        git(sub_origin, "add", ".")
        git(sub_origin, "commit", "-q", "-m", "sub")

        self.init_git_repo()
        git(self.source, "submodule", "add", "-q", str(sub_origin), "sub")
        git(self.source, "commit", "-q", "-m", "init")
        git(self.source, "submodule", "deinit", "-q", "--force", "sub")

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            pack(self.source, self.archive, tracked_only=True)

        self.assertIn("submodule", stderr.getvalue())
        self.assertIn("sub", stderr.getvalue())
        self.restore()


class DuplicateTrackedPathTests(PackTestCase):
    """Git lists an unmerged path once per index stage."""

    def setUp(self) -> None:
        super().setUp()
        self.init_git_repo()
        (self.source / "pkg").mkdir()
        (self.source / "keep.txt").write_text("keep\n")
        (self.source / "pkg" / "conflict.txt").write_text("SYNTHETIC_CONFLICT\n")
        git(self.source, "add", "keep.txt")
        add_conflict(self.source, "pkg/conflict.txt")

    def run_cli(self, output: Path, *options: str) -> tuple[int, str]:
        from flat_packager.pack import main as pack_main

        command = ["flat-pack", str(self.source), str(output), "--tracked-only", *options]
        with (
            patch.object(sys, "argv", command),
            redirect_stderr(io.StringIO()) as stderr,
            redirect_stdout(io.StringIO()),
        ):
            return pack_main(), stderr.getvalue()

    def file_records(self) -> list[str]:
        """Every file record's path, keeping the repeats archive_paths() hides."""
        return [
            record["path"]
            for _line, record in read_json_lines(self.archive)
            if record["type"] == "file"
        ]

    def verify(self, archive: Path) -> None:
        restore_archive(
            archive_path=archive,
            output_dir=self.work_dir / "unused",
            overwrite=False,
            verify_only=True,
            no_symlinks=False,
        )

    def test_conflict_keeps_the_previous_archive(self) -> None:
        for version in ("1", "2"):
            for suffix in ("txt", "txt.gz"):
                with self.subTest(version=version, suffix=suffix):
                    options = ("--format-version", version)
                    output = self.work_dir / f"v{version}.{suffix}"
                    status, stderr = self.run_cli(output, *options)
                    self.assertEqual(status, 1)
                    self.assertFalse(output.exists())

                    self.assertEqual(self.run_cli(output, *options, "--include", "keep.txt")[0], 0)
                    previous = output.read_bytes()
                    status, stderr = self.run_cli(output, *options)
                    self.assertEqual(status, 1)
                    self.assertEqual(output.read_bytes(), previous)
                    self.verify(output)

                    self.assertEqual(stderr.count("\n"), 1)
                    self.assertTrue(stderr.startswith("error: "), stderr)
                    self.assertIn("pkg/conflict.txt", stderr)
                    self.assertIn("git add", stderr)
                    self.assertIn("--exclude", stderr)
                    self.assertNotIn("SYNTHETIC_CONFLICT", stderr)

    def test_conflict_raises_value_error_for_python_callers(self) -> None:
        with self.assertRaisesRegex(ValueError, "more than once.*pkg/conflict.txt"):
            pack(self.source, self.archive, tracked_only=True)
        self.assertFalse(self.archive.exists())

    def test_file_directory_conflict_is_rejected(self) -> None:
        # Git lists "x" once here, but it is also the parent of "x/y".
        (self.source / "x").mkdir()
        (self.source / "x" / "y").write_text("y\n")
        git(self.source, "add", "x/y")
        add_conflict(self.source, "x", stages=(b"2",))
        self.archive.write_bytes(b"previous")
        for options in (
            ("--format-version", "1"),
            ("--format-version", "2"),
            ("--output-format", "markdown"),
        ):
            with self.subTest(options=options):
                status, stderr = self.run_cli(self.archive, *options, "--include", "x")
                self.assertEqual(status, 1)
                self.assertIn("more than once: x (", stderr)
                self.assertEqual(self.archive.read_bytes(), b"previous")

    def test_conflict_outside_the_selection_does_not_block(self) -> None:
        (self.source / "lib").mkdir()
        (self.source / "lib" / "a.txt").write_text("a\n")
        git(self.source, "add", "lib/a.txt")
        for options, expected in (
            ({"include_patterns": ["keep.txt"]}, ["keep.txt"]),
            ({"exclude_patterns": ["pkg/conflict.txt"]}, ["keep.txt", "lib/a.txt"]),
            ({"subdir": "lib"}, ["lib/a.txt"]),
        ):
            with self.subTest(options=options):
                pack(self.source, self.archive, tracked_only=True, **options)
                self.assertEqual(self.file_records(), expected)
                self.verify(self.archive)

    def test_resolved_conflict_packs_once(self) -> None:
        # Same content under another path is not a repeat.
        shutil.copy(self.source / "pkg" / "conflict.txt", self.source / "pkg" / "twin.txt")
        git(self.source, "add", ".")
        pack(self.source, self.archive, tracked_only=True)
        self.assertEqual(self.file_records(), ["keep.txt", "pkg/conflict.txt", "pkg/twin.txt"])
        restored = self.restore()
        for rel in self.file_records():
            self.assertEqual((restored / rel).read_bytes(), (self.source / rel).read_bytes())

    def test_walk_packs_a_conflicted_file_once(self) -> None:
        pack(self.source, self.archive, respect_gitignore=True)
        self.assertEqual(self.file_records(), ["keep.txt", "pkg/conflict.txt"])
        self.verify(self.archive)

    @unittest.skipIf(os.name == "nt", "Windows does not allow control characters in names")
    def test_conflicted_name_is_escaped_in_the_diagnostic(self) -> None:
        name = "bad\x1b[2J.txt"
        (self.source / name).write_text("x\n")
        add_conflict(self.source, name)
        status, stderr = self.run_cli(self.archive, "--include", "bad*")
        self.assertEqual(status, 1)
        self.assertNotIn("\x1b", stderr)
        self.assertIn("bad\\x1b[2J.txt", stderr)


class ExcludeMatchingTests(unittest.TestCase):
    def assertExcluded(self, path: str, pattern: str) -> None:
        self.assertTrue(is_excluded(path, [pattern]), f"{pattern!r} should exclude {path!r}")

    def assertKept(self, path: str, pattern: str) -> None:
        self.assertFalse(is_excluded(path, [pattern]), f"{pattern!r} should keep {path!r}")

    def test_pattern_without_slash_matches_any_component(self) -> None:
        self.assertExcluded("node_modules", "node_modules")
        self.assertExcluded("pkg/node_modules", "node_modules")
        self.assertExcluded("pkg/node_modules/x/y.js", "node_modules")
        self.assertExcluded("a/b/c.pyc", "*.pyc")
        self.assertExcluded("c.pyc", "*.pyc")
        self.assertKept("a/b/c.py", "*.pyc")
        self.assertKept("my_node_modules_notes.md", "node_modules")

    def test_pattern_with_slash_is_anchored_to_root(self) -> None:
        self.assertExcluded("node_modules/x", "node_modules/*")
        self.assertExcluded("node_modules/x/y/z.js", "node_modules/*")
        self.assertKept("pkg/node_modules/x", "node_modules/*")
        self.assertExcluded("src/gen", "src/gen")
        self.assertExcluded("src/gen/a.py", "src/gen")
        self.assertKept("lib/src/gen/a.py", "src/gen")
        self.assertExcluded("docs/x", "/docs")
        self.assertKept("a/docs/x", "/docs")

    def test_single_star_does_not_cross_slash(self) -> None:
        self.assertExcluded("src/a.py", "src/*.py")
        self.assertKept("src/sub/a.py", "src/*.py")

    def test_double_star(self) -> None:
        self.assertExcluded("pkg/node_modules/x", "**/node_modules")
        self.assertExcluded("node_modules/x", "**/node_modules")
        self.assertExcluded("src/a/b/c.py", "src/**/*.py")
        self.assertExcluded("src/c.py", "src/**/*.py")
        self.assertKept("lib/c.py", "src/**/*.py")
        self.assertExcluded("build/a/b", "build/**")

    def test_trailing_slash_and_character_classes(self) -> None:
        self.assertExcluded("a/dist/x", "dist/")
        self.assertExcluded("file1.txt", "file[0-9].txt")
        self.assertKept("fileA.txt", "file[0-9].txt")
        self.assertExcluded("fileA.txt", "file[!0-9].txt")
        self.assertExcluded("a?b", "a[?]b")

    def test_character_class_edge_cases(self) -> None:
        self.assertExcluded("1.txt", "[!-a]*")
        self.assertKept("-.txt", "[!-a]*")
        self.assertKept("a.txt", "[!-a]*")
        self.assertExcluded("-x", "[a-]x")
        self.assertExcluded("]x", "[]]x")
        self.assertExcluded("ax", "[!]]x")
        self.assertExcluded("[x", "[x")  # unclosed class is a literal '['
        self.assertExcluded("[z-a", "[z-a")  # unclosed, so no range to reject
        self.assertKept("z", "[z-a")
        self.assertExcluded("bx", "[^a]x")

    def test_newlines_in_names_are_matched(self) -> None:
        self.assertExcluded("build/a\nb", "build/**")
        self.assertExcluded("a\nb.log", "*.log")
        self.assertExcluded("x/a\nb", "x/a?b")

    def test_many_stars_do_not_backtrack_exponentially(self) -> None:
        # The old regex translation took minutes here; this is linear.
        pattern = "*a" * 30 + "b"
        self.assertKept("a" * 5000, pattern)
        self.assertKept("/".join(["a" * 50] * 50), "**/" * 20 + pattern)

    def test_invalid_patterns_are_value_errors(self) -> None:
        for pattern in ("", "/", "**", "/**", "**/**", "[z-a]"):
            with self.subTest(pattern=pattern):
                with self.assertRaises(ValueError):
                    is_excluded("x", [pattern])

    def test_whitespace_is_significant(self) -> None:
        self.assertExcluded("data ", "data ")
        self.assertKept("data", "data ")

    def test_walk_prunes_nested_excluded_directories(self) -> None:
        work = Path(tempfile.mkdtemp(prefix="flat-packager-pack-test-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        root = work / "src"
        (root / "pkg" / "node_modules" / "dep").mkdir(parents=True)
        (root / "pkg" / "node_modules" / "dep" / "index.js").write_text("x\n")
        (root / "pkg" / "main.js").write_text("y\n")
        archive = work / "out.txt"

        pack(root, archive, exclude_patterns=["node_modules"])

        paths = archive_paths(archive)
        self.assertIn("pkg/main.js", paths)
        self.assertFalse(any("node_modules" in path for path in paths), paths)


class RemoteRootNameTests(unittest.TestCase):
    def test_repo_name_from_source(self) -> None:
        cases = {
            "owner/repo": "repo",
            "gh:owner/repo": "repo",
            "https://github.com/owner/my-repo.git": "my-repo",
            "https://github.com/owner/my-repo": "my-repo",
            "https://github.com/owner/my-repo/": "my-repo",
            "git@github.com:owner/thing.git": "thing",
            "ssh://git@host/x/y.git": "y",
            "https://host/": "repo",
            "https://host/..": "repo",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(repo_name_from_source(source), expected)

    def test_remote_clone_directory_uses_repo_name(self) -> None:
        with patch("flat_packager.pack.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            clone_path, temp_dir = _prepare_source("gh:owner/widgets")
        self.addCleanup(shutil.rmtree, temp_dir, ignore_errors=True)
        self.assertEqual(clone_path.name, "widgets")
        self.assertEqual(run.call_args.args[0][-1], str(Path(temp_dir) / "widgets"))


class SourceTests(unittest.TestCase):
    def setUp(self) -> None:
        # Relative sources are resolved against the working directory.
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-source-"))
        self.addCleanup(shutil.rmtree, self.work_dir, ignore_errors=True)
        old_cwd = os.getcwd()
        os.chdir(self.work_dir)
        self.addCleanup(os.chdir, old_cwd)

    def clone(self, source: str) -> subprocess.CompletedProcess:
        with patch("flat_packager.pack.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            _clone_path, temp_dir = _prepare_source(source)
        self.addCleanup(shutil.rmtree, temp_dir, ignore_errors=True)
        return run.call_args

    def test_missing_local_path_is_not_sent_to_github(self) -> None:
        (self.work_dir / "src").mkdir()
        for source in ("nosuchdir/sub", "src/typo"):
            with self.subTest(source=source), patch("flat_packager.pack.subprocess.run") as run:
                with self.assertRaisesRegex(SystemExit, f"use gh:{source}"):
                    _prepare_source(source)
                run.assert_not_called()

    def test_gh_prefix_clones_from_github_without_prompting(self) -> None:
        call = self.clone("gh:owner/widgets")
        command = call.args[0]
        self.assertEqual(command[-3:-1], ["--", "https://github.com/owner/widgets.git"])
        self.assertEqual(call.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertIn("PATH", call.kwargs["env"])
        call = self.clone("gh:owner/widgets.git")
        self.assertEqual(call.args[0][-2], "https://github.com/owner/widgets.git")

    def test_git_urls_are_cloned_as_given(self) -> None:
        for url in ("https://example.com/a/b.git", "git@github.com:owner/repo.git"):
            with self.subTest(url=url):
                self.assertEqual(self.clone(url).args[0][-2], url)

    def test_malformed_gh_source_is_rejected(self) -> None:
        for source in ("gh:", "gh:owner", "gh:a/b/c", "gh:../x"):
            with self.subTest(source=source), patch("flat_packager.pack.subprocess.run") as run:
                with self.assertRaisesRegex(SystemExit, "expected gh:owner/repo"):
                    _prepare_source(source)
                run.assert_not_called()

    def test_interrupted_clone_removes_temp_dir(self) -> None:
        clone_paths = []

        def interrupted_clone(command, **_kwargs):
            clone_paths.append(Path(command[-1]))
            raise KeyboardInterrupt

        with patch("flat_packager.pack.subprocess.run", side_effect=interrupted_clone):
            with self.assertRaises(KeyboardInterrupt):
                _prepare_source("gh:owner/widgets")
        self.assertEqual(len(clone_paths), 1)
        self.assertFalse(clone_paths[0].parent.exists())

    def test_existing_local_path_wins(self) -> None:
        (self.work_dir / "owner" / "repo").mkdir(parents=True)
        with patch("flat_packager.pack.subprocess.run") as run:
            path, temp_dir = _prepare_source("owner/repo")
        run.assert_not_called()
        self.assertIsNone(temp_dir)
        self.assertEqual(path, (self.work_dir / "owner" / "repo").resolve())


class WalkRaceTests(PackTestCase):
    def test_directory_swapped_for_symlink_mid_walk_is_not_followed(self) -> None:
        outside = self.work_dir / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("s\n")
        child = self.source / "a" / "child"
        child.mkdir(parents=True)
        (child / "inner.txt").write_text("i\n")
        paths = select_paths(
            self.source,
            self.archive,
            tracked_only=False,
            include_git=False,
            exclude_patterns=[],
            respect_gitignore=False,
            include_patterns=[],
            subdir=None,
        )
        emitted = []
        with self.assertRaisesRegex(ValueError, "a/child changed while packing"):
            for rel, _path, _kind in paths:
                emitted.append(rel)
                if rel == "a":
                    # "a" has been listed, so "a/child" is queued as a directory.
                    child.rename(self.work_dir / "moved")
                    try:
                        child.symlink_to(outside, target_is_directory=True)
                    except OSError as exc:
                        self.skipTest(f"cannot create symlinks: {exc}")
        self.assertNotIn("a/child/secret.txt", emitted)


class FilenameTests(PackTestCase):
    @unittest.skipUnless(os.name == "posix", "literal backslashes in filenames")
    def test_selected_backslash_name_fails_before_replacing_output(self) -> None:
        self.init_git_repo()
        bad = r"bad\name.txt"
        (self.source / bad).write_bytes(b"bad")
        (self.source / "a.txt").write_bytes(b"ok")
        git(self.source, "add", ".")

        for version in (1, 2):
            for tracked in (False, True):
                with self.subTest(version=version, tracked=tracked):
                    options = dict(format_version=version, tracked_only=tracked)
                    self.archive.write_bytes(b"previous")
                    with self.assertRaisesRegex(ValueError, "unsupported backslash") as exc:
                        pack(self.source, self.archive, **options)
                    self.assertIn(repr(bad), str(exc.exception))
                    self.assertEqual(self.archive.read_bytes(), b"previous")

                    pack(self.source, self.archive, exclude_patterns=[bad], **options)
                    self.assertEqual(archive_paths(self.archive), {"a.txt": "file"})
                    restored = self.work_dir / f"restored-{version}-{tracked}"
                    restore_archive(self.archive, restored)
                    self.assertEqual((restored / "a.txt").read_bytes(), b"ok")

    @unittest.skipUnless(os.name == "posix", "literal backslashes in filenames")
    def test_backslash_in_directory_name_only_fails_if_selected(self) -> None:
        folder = self.source / r"bad\dir"
        folder.mkdir()
        (folder / "child").touch()
        (self.source / "keep").touch()
        pack(self.source, self.archive, include_patterns=["keep"])
        with self.assertRaisesRegex(ValueError, "unsupported backslash"):
            pack(self.source, self.archive)
        self.assertEqual(archive_paths(self.archive), {"keep": "file"})

    def test_non_utf8_relative_path_is_rejected(self) -> None:
        bad = self.source / "caf\udce9.txt"
        with self.assertRaisesRegex(ValueError, "not valid UTF-8"):
            safe_relative_path(self.source, bad)

    @unittest.skipIf(sys.platform == "darwin" or os.name == "nt", "filesystem requires UTF-8 names")
    def test_non_utf8_filename_fails_pack_cleanly(self) -> None:
        name = os.fsencode(self.source) + b"/caf\xe9.txt"
        try:
            with open(name, "wb") as handle:
                handle.write(b"x")
        except OSError as exc:
            self.skipTest(f"cannot create non-UTF-8 filename: {exc}")
        with self.assertRaisesRegex(ValueError, "not valid UTF-8"):
            pack(self.source, self.archive)
        # The error suggests --exclude; that must actually work.
        pack(self.source, self.archive, exclude_patterns=["caf*.txt"])


class OutputSkipTests(PackTestCase):
    def test_output_inside_source_is_skipped(self) -> None:
        (self.source / "a.txt").write_text("a\n")
        archive = self.source / "out.flat.txt"
        pack(self.source, archive)
        paths = archive_paths(archive)
        self.assertIn("a.txt", paths)
        self.assertNotIn("out.flat.txt", paths)

    def test_symlink_to_output_is_kept(self) -> None:
        (self.source / "a.txt").write_text("a\n")
        archive = self.source / "out.flat.txt"
        try:
            os.symlink("out.flat.txt", self.source / "latest.txt")
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        pack(self.source, archive)
        paths = archive_paths(archive)
        self.assertEqual(paths.get("latest.txt"), "symlink")
        self.assertNotIn("out.flat.txt", paths)


class StreamingPackTests(PackTestCase):
    def test_large_file_is_packed_with_bounded_memory(self) -> None:
        import tracemalloc

        size = 24 * 1024 * 1024
        chunk = 256 * 1024
        with (self.source / "big.bin").open("wb") as handle:
            block = bytes(range(256)) * 4096  # 1 MiB
            for _ in range(size // len(block)):
                handle.write(block)

        tracemalloc.start()
        try:
            pack(self.source, self.archive, chunk_size=chunk)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        self.assertLess(peak, 12 * 1024 * 1024, f"peak traced memory {peak} bytes")
        records = [record for _line, record in read_json_lines(self.archive)]
        header = next(r for r in records if r.get("path") == "big.bin")
        self.assertEqual(header["size"], size)
        self.assertEqual(header["chunks"], size // chunk)
        self.assertEqual(records[-1]["bytes"], size)
        restored = self.restore()
        self.assertEqual((restored / "big.bin").stat().st_size, size)

    def test_each_source_file_is_opened_once(self) -> None:
        (self.source / "big.bin").write_bytes(b"\x00\x01" * 5000)
        (self.source / "small.py").write_text("x = 1\n", encoding="utf-8")
        (self.source / "data.txt").write_bytes(b"\xff\xfe not utf8")
        opened: list[str] = []
        real_open = os.open

        def counting_open(path, flags, *args, **kwargs):
            opened.append(os.fsdecode(path))
            return real_open(path, flags, *args, **kwargs)

        real_path_open = Path.open
        source_dir = self.source

        def path_open(path: Path, *args, **kwargs):
            if path.parent == source_dir:
                raise AssertionError(f"source opened via Path.open: {path}")
            return real_path_open(path, *args, **kwargs)

        with (
            patch("flat_packager.pack.os.open", side_effect=counting_open),
            patch.object(
                Path, "read_bytes", side_effect=AssertionError("read_bytes must not be used")
            ),
            patch.object(Path, "open", path_open),
        ):
            pack(self.source, self.archive, chunk_size=1024, text_encoding="auto")

        for name in ("big.bin", "small.py", "data.txt"):
            matches = [p for p in opened if p.endswith(os.sep + name)]
            self.assertEqual(len(matches), 1, f"{name} opened {len(matches)} times")
        restored = self.restore()
        self.assertEqual((restored / "big.bin").read_bytes(), b"\x00\x01" * 5000)
        self.assertEqual((restored / "data.txt").read_bytes(), b"\xff\xfe not utf8")

    def test_file_growing_during_pack_is_a_clear_error(self) -> None:
        target = self.source / "log.bin"
        target.write_bytes(b"a" * 10_000)
        real_read = os.read
        grown = []

        def growing_read(fd, n):
            data = real_read(fd, n)
            if not grown:
                grown.append(True)
                with open(target, "ab") as handle:
                    handle.write(b"b" * 5_000)
            return data

        with patch("flat_packager.pack.os.read", side_effect=growing_read):
            with self.assertRaisesRegex(ValueError, "changed while packing"):
                pack(self.source, self.archive, chunk_size=1024)

    def test_file_shrinking_during_pack_is_a_clear_error(self) -> None:
        target = self.source / "log.py"
        target.write_text("x = 1\n" * 1000, encoding="utf-8")
        real_read = os.read
        shrunk = []

        def shrinking_read(fd, n):
            if not shrunk:
                shrunk.append(True)
                os.truncate(target, 10)
            return real_read(fd, n)

        with patch("flat_packager.pack.os.read", side_effect=shrinking_read):
            with self.assertRaisesRegex(ValueError, "changed while packing"):
                pack(self.source, self.archive, text_encoding="auto")

    def test_text_above_inline_limit_is_chunked(self) -> None:
        (self.source / "big.py").write_text("y = 2\n" * 2000, encoding="utf-8")
        (self.source / "small.py").write_text("x = 1\n", encoding="utf-8")
        pack(
            self.source,
            self.archive,
            text_encoding="auto",
            chunk_size=4096,
            max_inline_text_bytes=1024,
        )
        records = {
            r.get("path"): r for _l, r in read_json_lines(self.archive) if r.get("type") == "file"
        }
        self.assertEqual(records["small.py"]["encoding"], "utf8")
        self.assertEqual(records["big.py"]["encoding"], "base64-chunks")
        restored = self.restore()
        self.assertEqual((restored / "big.py").read_text(), "y = 2\n" * 2000)

    def test_max_file_bytes_still_enforced(self) -> None:
        (self.source / "a.bin").write_bytes(b"x" * 100)
        with self.assertRaisesRegex(ValueError, "max-file-bytes"):
            pack(self.source, self.archive, max_file_bytes=50)

    def test_v1_format_still_round_trips(self) -> None:
        (self.source / "a.bin").write_bytes(bytes(range(256)) * 10)
        (self.source / "b.py").write_text("x = 1\n")
        pack(self.source, self.archive, format_version=1, text_encoding="auto")
        records = {
            r.get("path"): r for _l, r in read_json_lines(self.archive) if r.get("type") == "file"
        }
        self.assertEqual(records["a.bin"]["encoding"], "base64")
        self.assertEqual(records["b.py"]["encoding"], "utf8")
        restored = self.restore()
        self.assertEqual((restored / "a.bin").read_bytes(), bytes(range(256)) * 10)


class GitignoreTests(PackTestCase):
    def make_repo(self) -> None:
        self.init_git_repo()
        (self.source / ".gitignore").write_text(
            ".env\nnode_modules/\n*.log\n!keep.log\n", encoding="utf-8"
        )
        (self.source / "node_modules" / "dep").mkdir(parents=True)
        (self.source / "node_modules" / "dep" / "index.js").write_text("x\n")
        (self.source / "src").mkdir()
        (self.source / "src" / ".gitignore").write_text("generated/\n")
        (self.source / "src" / "generated").mkdir()
        (self.source / "src" / "generated" / "g.py").write_text("g\n")
        (self.source / "src" / "app.py").write_text("app\n")
        (self.source / ".env").write_text("SECRET=1\n")
        (self.source / "debug.log").write_text("log\n")
        (self.source / "keep.log").write_text("keep\n")
        (self.source / "empty").mkdir()

    def test_gitignore_is_respected(self) -> None:
        self.make_repo()
        pack(self.source, self.archive, respect_gitignore=True)
        paths = archive_paths(self.archive)
        for kept in (".gitignore", "src/.gitignore", "src/app.py", "keep.log", "empty"):
            self.assertIn(kept, paths)
        for dropped in (
            ".env",
            "debug.log",
            "node_modules",
            "node_modules/dep/index.js",
            "src/generated",
            "src/generated/g.py",
        ):
            self.assertNotIn(dropped, paths)
        self.restore()

    def test_gitignore_rules_inside_checked_out_submodules_apply(self) -> None:
        def make_repo(path: Path, ignore: str, tracked: str) -> None:
            path.mkdir()
            self.init_git_repo(path)
            (path / ".gitignore").write_text(ignore, encoding="utf-8")
            (path / tracked).write_text("tracked\n", encoding="utf-8")
            git(path, "add", ".")
            git(path, "commit", "-q", "-m", "init")

        make_repo(self.work_dir / "inner-origin", "inner-secret.txt\n", "inner.py")
        make_repo(self.work_dir / "sub-origin", "private.txt\ncache/\n", "lib.py")
        sub_origin = self.work_dir / "sub-origin"
        git(sub_origin, "submodule", "add", "-q", str(self.work_dir / "inner-origin"), "inner")
        git(sub_origin, "commit", "-q", "-m", "nested")

        self.init_git_repo()
        (self.source / "main.py").write_text("y = 2\n", encoding="utf-8")
        git(self.source, "submodule", "add", "-q", str(sub_origin), "vendor/sub")
        git(self.source, "submodule", "update", "-q", "--init", "--recursive")
        git(self.source, "commit", "-q", "-m", "init")
        sub = self.source / "vendor" / "sub"
        (sub / "private.txt").write_text("secret\n", encoding="utf-8")
        (sub / "cache").mkdir()
        (sub / "cache" / "blob").write_text("cached\n", encoding="utf-8")
        (sub / "inner" / "inner-secret.txt").write_text("secret\n", encoding="utf-8")
        (sub / "new.py").write_text("untracked but not ignored\n", encoding="utf-8")

        pack(self.source, self.archive, respect_gitignore=True)
        paths = archive_paths(self.archive)
        for kept in (
            "main.py",
            "vendor/sub/lib.py",
            "vendor/sub/new.py",
            "vendor/sub/inner/inner.py",
        ):
            self.assertIn(kept, paths)
        for dropped in (
            "vendor/sub/private.txt",
            "vendor/sub/cache",
            "vendor/sub/cache/blob",
            "vendor/sub/inner/inner-secret.txt",
        ):
            self.assertNotIn(dropped, paths)

    def test_embedded_repo_without_gitmodules_keeps_its_ignore_rules(self) -> None:
        self.init_git_repo()
        (self.source / "a.py").write_text("a\n", encoding="utf-8")
        inner = self.source / "inner"
        inner.mkdir()
        self.init_git_repo(inner)
        (inner / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
        (inner / "x.py").write_text("x\n", encoding="utf-8")
        git(inner, "add", ".")
        git(inner, "commit", "-q", "-m", "inner")
        git(self.source, "add", "a.py", "inner")  # a gitlink, no .gitmodules
        (inner / "secret.txt").write_text("secret\n", encoding="utf-8")

        with redirect_stderr(io.StringIO()):
            pack(self.source, self.archive, respect_gitignore=True)
        paths = archive_paths(self.archive)
        self.assertIn("inner/x.py", paths)
        self.assertNotIn("inner/secret.txt", paths)

    def test_unreadable_submodule_is_packed_without_its_rules(self) -> None:
        self.init_git_repo()
        (self.source / "main.py").write_text("y = 2\n", encoding="utf-8")
        (self.source / ".gitmodules").write_text(
            '[submodule "sub"]\n\tpath = sub\n\turl = ./nowhere\n', encoding="utf-8"
        )
        sub_origin = self.work_dir / "sub-origin"
        sub_origin.mkdir()
        self.init_git_repo(sub_origin)
        (sub_origin / "lib.py").write_text("x\n", encoding="utf-8")
        git(sub_origin, "add", ".")
        git(sub_origin, "commit", "-q", "-m", "sub")
        head = subprocess.run(
            ["git", "-C", str(sub_origin), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        git(self.source, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
        (self.source / "sub").mkdir()
        (self.source / "sub" / ".git").write_text("gitdir: /nonexistent/modules/sub\n")
        (self.source / "sub" / "lib.py").write_text("x\n", encoding="utf-8")

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            pack(self.source, self.archive, respect_gitignore=True)
        self.assertIn("not applying .gitignore rules inside submodule sub", stderr.getvalue())
        self.assertIn("sub/lib.py", archive_paths(self.archive))

    def test_tracked_file_matching_gitignore_is_kept(self) -> None:
        self.make_repo()
        git(self.source, "add", "-f", "debug.log")
        pack(self.source, self.archive, respect_gitignore=True)
        self.assertIn("debug.log", archive_paths(self.archive))

    def test_no_gitignore_packs_everything(self) -> None:
        self.make_repo()
        with redirect_stderr(io.StringIO()):
            pack(self.source, self.archive, respect_gitignore=False)
        paths = archive_paths(self.archive)
        self.assertIn(".env", paths)
        self.assertIn("node_modules/dep/index.js", paths)

    def test_non_git_directory_is_walked(self) -> None:
        (self.source / "a.txt").write_text("a\n")
        (self.source / ".gitignore").write_text("a.txt\n")
        pack(self.source, self.archive, respect_gitignore=True)
        self.assertIn("a.txt", archive_paths(self.archive))

    def test_enclosing_repo_that_ignores_everything_does_not_drop_files(self) -> None:
        # A home-directory dotfiles repo commonly ignores everything. A project
        # below it that is not part of that repo must still be packed in full.
        home = self.work_dir / "home"
        project = home / "project"
        (project / "src").mkdir(parents=True)
        (project / "src" / "a.py").write_text("a\n")
        (project / "README.md").write_text("r\n")
        self.init_git_repo(home)
        for rules in ("*\n", "*\n!*/\n"):
            with self.subTest(rules=rules):
                (home / ".gitignore").write_text(rules)
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    pack(project, self.archive, respect_gitignore=True)
                paths = archive_paths(self.archive)
                self.assertIn("src/a.py", paths)
                self.assertIn("README.md", paths)
                self.assertIn("not applying", stderr.getvalue())

    def test_tracked_subdirectory_of_repo_respects_gitignore(self) -> None:
        self.make_repo()
        git(self.source, "add", "src/app.py", "src/.gitignore")
        git(self.source, "commit", "-q", "-m", "init")
        pack(self.source / "src", self.archive, respect_gitignore=True)
        paths = archive_paths(self.archive)
        self.assertIn("app.py", paths)
        self.assertNotIn("generated", paths)

    def test_cli_respects_gitignore_by_default(self) -> None:
        from flat_packager.pack import main as pack_main

        self.make_repo()
        argv = ["flat-pack", str(self.source), str(self.archive)]
        with (
            patch.object(sys, "argv", argv),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(pack_main(), 0)
        self.assertNotIn(".env", archive_paths(self.archive))

        self.archive.unlink()
        with (
            patch.object(sys, "argv", argv + ["--no-gitignore"]),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(pack_main(), 0)
        self.assertIn(".env", archive_paths(self.archive))


class SecretWarningTests(PackTestCase):
    def test_likely_secret_files_warn(self) -> None:
        for name in (
            ".env",
            ".env.production",
            "server.pem",
            "id_rsa",
            ".npmrc",
            "credentials-prod.json",
        ):
            (self.source / name).write_text("x\n")
        for name in (".env.example", "id_rsa.pub", "app.py", "keys.py"):
            (self.source / name).write_text("x\n")

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            pack(self.source, self.archive)
        output = stderr.getvalue()
        for name in (
            ".env",
            ".env.production",
            "server.pem",
            "id_rsa",
            ".npmrc",
            "credentials-prod.json",
        ):
            self.assertIn(f"likely secret file: {name}\n", output)
        for name in (".env.example", "id_rsa.pub", "app.py", "keys.py"):
            self.assertNotIn(f"likely secret file: {name}\n", output)

    def test_fail_on_secrets_errors_and_leaves_no_archive(self) -> None:
        (self.source / "app.py").write_text("x\n")
        (self.source / "deploy.key").write_text("k\n")
        with redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "deploy.key"):
                pack(self.source, self.archive, fail_on_secrets=True)
        self.assertFalse(self.archive.exists())

    def test_failed_pack_removes_partial_archive(self) -> None:
        (self.source / "a.txt").write_text("a\n")
        (self.source / "b.bin").write_bytes(b"x" * 100)
        with self.assertRaises(ValueError):
            pack(self.source, self.archive, max_file_bytes=50)
        self.assertFalse(self.archive.exists())


class TextEncodingDefaultTests(PackTestCase):
    def run_cli(self, *extra: str) -> dict[str, dict]:
        from flat_packager.pack import main as pack_main

        argv = ["flat-pack", str(self.source), str(self.archive), *extra]
        with (
            patch.object(sys, "argv", argv),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(pack_main(), 0)
        return {r["path"]: r for _l, r in read_json_lines(self.archive) if r.get("type") == "file"}

    def write_sources(self) -> None:
        (self.source / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.source / "latin1.py").write_bytes(b"s = '\xe9'\n")  # not valid UTF-8
        (self.source / "data.bin").write_bytes(bytes(range(256)))

    def test_cli_default_stores_text_as_utf8(self) -> None:
        self.write_sources()
        records = self.run_cli()
        self.assertEqual(records["app.py"]["encoding"], "utf8")
        self.assertEqual(records["latin1.py"]["encoding"], "base64-chunks")
        self.assertEqual(records["data.bin"]["encoding"], "base64-chunks")
        header = next(read_json_lines(self.archive))[1]
        self.assertEqual(header["text_encoding"], "auto")
        restored = self.restore()
        self.assertEqual((restored / "latin1.py").read_bytes(), b"s = '\xe9'\n")
        self.assertEqual((restored / "data.bin").read_bytes(), bytes(range(256)))

    def test_cli_base64_keeps_old_output(self) -> None:
        self.write_sources()
        records = self.run_cli("--text-encoding", "base64")
        self.assertEqual({r["encoding"] for r in records.values()}, {"base64-chunks"})
        header = next(read_json_lines(self.archive))[1]
        self.assertNotIn("text_encoding", header)


class FormatSpecExampleTests(PackTestCase):
    def test_format_spec_example_archive_is_valid(self) -> None:
        spec = (Path(__file__).resolve().parents[1] / "docs" / "FORMAT.md").read_text(
            encoding="utf-8"
        )
        example = spec.split("```jsonl\n", 1)[1].split("```", 1)[0]
        self.archive.write_text(example, encoding="utf-8")
        restored = self.restore()
        self.assertEqual((restored / "README.md").read_text(), "# Demo\n")
        self.assertEqual((restored / "src" / "app.py").read_text(), 'print("hi")\n')
        self.assertEqual(len((restored / "logo.png").read_bytes()), 16)
        self.assertTrue((restored / "empty").is_dir())


class IncludeAndSubdirTests(PackTestCase):
    def make_tree(self) -> None:
        (self.source / "src" / "pkg" / "deep").mkdir(parents=True)
        (self.source / "src" / "empty").mkdir()
        (self.source / "docs").mkdir()
        (self.source / "README.md").write_text("readme\n")
        (self.source / "setup.cfg").write_text("cfg\n")
        (self.source / "src" / "a.py").write_text("a\n")
        (self.source / "src" / "pkg" / "b.py").write_text("b\n")
        (self.source / "src" / "pkg" / "deep" / "c.py").write_text("c\n")
        (self.source / "src" / "pkg" / "data.json").write_text("{}\n")
        (self.source / "docs" / "guide.md").write_text("guide\n")
        os.chmod(self.source / "src" / "pkg", 0o750)

    def test_include_globs_select_files_and_keep_parent_dirs(self) -> None:
        self.make_tree()
        pack(self.source, self.archive, include_patterns=["src/**/*.py", "README.md"])
        paths = archive_paths(self.archive)
        self.assertEqual(
            {p for p, t in paths.items() if t == "file"},
            {"README.md", "src/a.py", "src/pkg/b.py", "src/pkg/deep/c.py"},
        )
        self.assertEqual(
            {p for p, t in paths.items() if t == "dir"}, {"src", "src/pkg", "src/pkg/deep"}
        )
        records = {r["path"]: r for _l, r in read_json_lines(self.archive) if "path" in r}
        if os.name != "nt":  # Windows has no POSIX directory permissions
            self.assertEqual(records["src/pkg"]["mode"], 0o750)
        restored = self.restore()
        self.assertEqual((restored / "src" / "pkg" / "deep" / "c.py").read_text(), "c\n")

    def test_include_directory_takes_whole_subtree(self) -> None:
        self.make_tree()
        pack(self.source, self.archive, include_patterns=["docs", "src/empty"])
        paths = archive_paths(self.archive)
        self.assertEqual(set(paths), {"docs", "docs/guide.md", "src", "src/empty"})

    def test_exclude_applies_after_include(self) -> None:
        self.make_tree()
        pack(
            self.source,
            self.archive,
            include_patterns=["src"],
            exclude_patterns=["deep"],
        )
        paths = archive_paths(self.archive)
        self.assertIn("src/pkg/b.py", paths)
        self.assertFalse(any("deep" in p for p in paths))

    def test_include_matching_nothing_is_an_error(self) -> None:
        self.make_tree()
        with self.assertRaisesRegex(ValueError, "matched nothing"):
            pack(self.source, self.archive, include_patterns=["*.rs"])
        self.assertFalse(self.archive.exists())

    def test_include_with_tracked_only(self) -> None:
        self.make_tree()
        self.init_git_repo()
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", "init")
        pack(self.source, self.archive, tracked_only=True, include_patterns=["**/*.md"])
        paths = archive_paths(self.archive)
        self.assertEqual(
            {p for p, t in paths.items() if t == "file"}, {"README.md", "docs/guide.md"}
        )
        self.assertIn("docs", paths)

    def test_subdir_packs_subtree_with_repo_relative_paths(self) -> None:
        self.make_tree()
        pack(self.source, self.archive, subdir="src/pkg")
        paths = archive_paths(self.archive)
        self.assertEqual(
            set(paths),
            {
                "src",
                "src/pkg",
                "src/pkg/b.py",
                "src/pkg/data.json",
                "src/pkg/deep",
                "src/pkg/deep/c.py",
            },
        )
        header = next(read_json_lines(self.archive))[1]
        self.assertEqual(header["subdir"], "src/pkg")
        restored = self.restore()
        self.assertEqual((restored / "src" / "pkg" / "b.py").read_text(), "b\n")

    def test_subdir_from_current_directory_respects_root_relative_filters(self) -> None:
        self.init_git_repo()
        self.make_tree()
        (self.source / ".gitignore").write_text("/src/pkg/data.json\n")
        previous = Path.cwd()
        try:
            os.chdir(self.source)
            pack(
                Path("."),
                self.archive,
                subdir="src",
                respect_gitignore=True,
                exclude_patterns=["/src/a.py", "/src/pkg/deep"],
            )
        finally:
            os.chdir(previous)

        self.assertEqual(
            set(archive_paths(self.archive)), {"src", "src/empty", "src/pkg", "src/pkg/b.py"}
        )
        restored = self.restore()
        self.assertEqual((restored / "src/pkg/b.py").read_text(), "b\n")

    def test_subdir_with_tracked_only_and_include(self) -> None:
        self.make_tree()
        self.init_git_repo()
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", "init")
        pack(
            self.source,
            self.archive,
            tracked_only=True,
            subdir="src",
            include_patterns=["*.json"],
        )
        paths = archive_paths(self.archive)
        self.assertEqual({p for p, t in paths.items() if t == "file"}, {"src/pkg/data.json"})

    def test_bad_subdirs_are_rejected(self) -> None:
        self.make_tree()
        (self.source / "link").symlink_to("src")
        for subdir, message in (
            ("missing", "does not exist"),
            ("README.md", "not a directory"),
            ("link", "symlink"),
            ("../outside", "unsafe"),
            ("/etc", "unsafe"),
        ):
            with self.subTest(subdir=subdir):
                with self.assertRaisesRegex(ValueError, message):
                    pack(self.source, self.archive, subdir=subdir)

    def test_cli_include_and_subdir(self) -> None:
        from flat_packager.pack import main as pack_main

        self.make_tree()
        argv = [
            "flat-pack",
            str(self.source),
            str(self.archive),
            "--subdir",
            "src/",
            "--include",
            "*.py",
            "--include",
            "*.json",
        ]
        with (
            patch.object(sys, "argv", argv),
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(pack_main(), 0)
        files = {p for p, t in archive_paths(self.archive).items() if t == "file"}
        self.assertEqual(
            files, {"src/a.py", "src/pkg/b.py", "src/pkg/deep/c.py", "src/pkg/data.json"}
        )

    @unittest.skipIf(os.name == "nt", "Windows strips trailing spaces from names")
    def test_subdir_keeps_significant_whitespace(self) -> None:
        (self.source / "data").mkdir()
        (self.source / "data" / "plain.txt").write_text("plain\n")
        (self.source / "data ").mkdir()
        (self.source / "data " / "spaced.txt").write_text("spaced\n")
        pack(self.source, self.archive, subdir="data ")
        files = {p for p, t in archive_paths(self.archive).items() if t == "file"}
        self.assertEqual(files, {"data /spaced.txt"})

    def test_subdir_inside_git_metadata_needs_include_git(self) -> None:
        self.init_git_repo()
        (self.source / "a.txt").write_text("a\n")
        for subdir in (".git", ".git/refs"):
            with self.subTest(subdir=subdir):
                with self.assertRaisesRegex(ValueError, "--include-git"):
                    pack(self.source, self.archive, subdir=subdir)
        pack(self.source, self.archive, subdir=".git", include_git=True)
        self.assertIn(".git/HEAD", archive_paths(self.archive))

    @unittest.skipIf(sys.platform == "darwin" or os.name == "nt", "filesystem requires UTF-8 names")
    def test_unselected_non_utf8_names_do_not_fail_include(self) -> None:
        (self.source / "keep.py").write_text("keep\n")
        try:
            os.mkdir(os.fsencode(self.source) + b"/d\xff")
            with open(os.fsencode(self.source) + b"/d\xff/x.bin", "wb") as handle:
                handle.write(b"x")
            with open(os.fsencode(self.source) + b"/f\xff.bin", "wb") as handle:
                handle.write(b"x")
        except OSError as exc:
            self.skipTest(f"cannot create non-UTF-8 filename: {exc}")
        pack(self.source, self.archive, include_patterns=["*.py"])
        self.assertEqual(archive_paths(self.archive), {"keep.py": "file"})
        with self.assertRaisesRegex(ValueError, "not valid UTF-8"):
            pack(self.source, self.archive, include_patterns=["*.bin"])


class NestedGitMetadataTests(PackTestCase):
    def test_nested_git_dirs_and_pointer_files_are_skipped(self) -> None:
        (self.source / "nested" / ".git").mkdir(parents=True)
        (self.source / "nested" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (self.source / "nested" / "code.py").write_text("x\n")
        (self.source / "sub").mkdir()
        (self.source / "sub" / ".git").write_text("gitdir: ../.git/modules/sub\n")
        (self.source / "sub" / "lib.py").write_text("y\n")

        pack(self.source, self.archive)
        paths = archive_paths(self.archive)
        self.assertIn("nested/code.py", paths)
        self.assertIn("sub/lib.py", paths)
        self.assertFalse([p for p in paths if ".git" in p.split("/")], paths)

        pack(self.source, self.archive, include_git=True)
        paths = archive_paths(self.archive)
        self.assertIn("nested/.git/HEAD", paths)
        self.assertIn("sub/.git", paths)

    def test_subdir_git_metadata_check_is_case_insensitive(self) -> None:
        self.init_git_repo()
        (self.source / "a.txt").write_text("a\n")
        if not (self.source / ".GIT").exists():  # case-sensitive filesystem
            (self.source / ".GIT").mkdir()
            (self.source / ".GIT" / "HEAD").write_text("x\n")
        with self.assertRaisesRegex(ValueError, "--include-git"):
            pack(self.source, self.archive, subdir=".GIT")
        pack(self.source, self.archive)
        self.assertFalse(
            [p for p in archive_paths(self.archive) if p.split("/")[0].lower() == ".git"]
        )

    def test_rejected_selection_leaves_existing_output_alone(self) -> None:
        self.init_git_repo()
        (self.source / ".gitignore").write_text("build/\n")
        (self.source / "build").mkdir()
        (self.source / "build" / "x.o").write_text("x\n")
        (self.source / "a.txt").write_text("a\n")
        self.archive.write_text("previous archive\n")
        for subdir, message in ((".git", "--include-git"), ("build", "ignored by .gitignore")):
            with self.subTest(subdir=subdir):
                with self.assertRaisesRegex(ValueError, message):
                    pack(self.source, self.archive, subdir=subdir, respect_gitignore=True)
                self.assertEqual(self.archive.read_text(), "previous archive\n")
        with self.assertRaisesRegex(ValueError, "matched nothing"):
            pack(self.source, self.archive, tracked_only=True, include_patterns=["*.nope"])
        self.assertEqual(self.archive.read_text(), "previous archive\n")


class FailedOutputTests(PackTestCase):
    def test_failed_pack_never_removes_a_device_or_hides_the_error(self) -> None:
        if not os.path.exists(os.devnull) or os.name == "nt":
            self.skipTest("needs /dev/null")
        (self.source / ".env").write_text("TOKEN=x\n")
        with redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "refusing to pack likely secret"):
                pack(self.source, Path(os.devnull), fail_on_secrets=True)
        self.assertTrue(stat.S_ISCHR(os.stat(os.devnull).st_mode))

    def test_include_matching_nothing_leaves_existing_output_alone(self) -> None:
        (self.source / "a.txt").write_text("a\n")
        self.archive.write_text("previous archive\n")
        with self.assertRaisesRegex(ValueError, "matched nothing"):
            pack(self.source, self.archive, include_patterns=["nomatch*"])
        self.assertEqual(self.archive.read_text(), "previous archive\n")

    def test_chunked_pack_to_dev_null_spools_to_temp_dir(self) -> None:
        if not os.path.exists(os.devnull) or os.name == "nt":
            self.skipTest("needs /dev/null")
        (self.source / "big.bin").write_bytes(os.urandom(5 * 1024 * 1024))
        pack(self.source, Path(os.devnull))

    @unittest.skipIf(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        "needs an unprivileged POSIX user",
    )
    def test_chunked_pack_into_read_only_directory_with_writable_output(self) -> None:
        (self.source / "big.bin").write_bytes(os.urandom(5 * 1024 * 1024))
        ro = self.work_dir / "ro"
        ro.mkdir()
        output = ro / "out.jsonl"
        output.write_text("old\n")
        ro.chmod(0o555)
        self.addCleanup(ro.chmod, 0o755)
        pack(self.source, output)
        self.assertIn("big.bin", archive_paths(output))

    @unittest.skipUnless(sys.platform == "darwin", "git precomposes Unicode names on macOS")
    def test_ignored_decomposed_unicode_names_are_skipped(self) -> None:
        self.init_git_repo()
        (self.source / ".gitignore").write_text("*.log\n")
        nfd = unicodedata.normalize("NFD", "caf\u00e9.log")
        with open(os.path.join(os.fsencode(self.source), nfd.encode("utf-8")), "wb") as handle:
            handle.write(b"x")
        (self.source / "plain.log").write_text("x\n")
        (self.source / "keep.txt").write_text("k\n")
        pack(self.source, self.archive, respect_gitignore=True)
        paths = archive_paths(self.archive)
        self.assertIn("keep.txt", paths)
        self.assertEqual([p for p in paths if p.endswith(".log")], [])


class OutputHandlingTests(PackTestCase):
    def test_chunk_spool_lives_in_the_output_staging_directory(self) -> None:
        import tempfile as tempfile_module

        (self.source / "big.bin").write_bytes(b"\x00" * 5000)
        dirs: list[object] = []
        real = tempfile_module.SpooledTemporaryFile

        def spy(*args, **kwargs):
            dirs.append(kwargs.get("dir"))
            return real(*args, **kwargs)

        with patch("flat_packager.pack.tempfile.SpooledTemporaryFile", side_effect=spy):
            pack(self.source, self.archive, chunk_size=1024)
        # Next to the output (same file system), in the staging directory.
        self.assertEqual(len(dirs), 1)
        spool_dir = Path(str(dirs[0]))
        self.assertTrue(spool_dir.name.startswith(".out.flat.txt.flat-pack-"), spool_dir)
        self.assertTrue(os.path.samefile(spool_dir.parent, self.archive.parent))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_unwritable_existing_output_is_left_alone(self) -> None:
        from flat_packager.markdown import build_markdown

        (self.source / "a.txt").write_text("a\n")
        self.archive.write_text("previous archive\n")
        os.chmod(self.archive, 0o444)
        with self.assertRaises(PermissionError):
            pack(self.source, self.archive)
        self.assertEqual(self.archive.read_text(), "previous archive\n")
        with self.assertRaises(PermissionError):
            build_markdown(self.source, self.archive, "x", False, False, [], None)
        self.assertEqual(self.archive.read_text(), "previous archive\n")


NEEDS_UNPRIVILEGED_POSIX = unittest.skipIf(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    "needs an unprivileged POSIX user",
)


class UnreadableDirectoryTests(PackTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.source / "keep.txt").write_text("k\n")
        self.locked = self.source / "locked"
        (self.locked / "inner").mkdir(parents=True)
        (self.locked / "inner" / "data.txt").write_text("d\n")
        self.locked.chmod(0)

    def tearDown(self) -> None:
        self.locked.chmod(0o755)
        super().tearDown()

    @NEEDS_UNPRIVILEGED_POSIX
    def test_unreadable_directory_fails_the_pack(self) -> None:
        self.archive.write_text("previous archive\n")
        with self.assertRaisesRegex(OSError, "cannot read directory locked: .*--exclude"):
            pack(self.source, self.archive)
        self.assertEqual(self.archive.read_text(), "previous archive\n")

    @NEEDS_UNPRIVILEGED_POSIX
    def test_excluding_the_unreadable_directory_works(self) -> None:
        pack(self.source, self.archive, exclude_patterns=["locked"])
        self.assertEqual(set(archive_paths(self.archive)), {"keep.txt"})

    @NEEDS_UNPRIVILEGED_POSIX
    def test_unreadable_directory_fails_markdown_export_and_cli(self) -> None:
        from flat_packager.markdown import build_markdown
        from flat_packager.pack import main as pack_main

        with self.assertRaisesRegex(OSError, "cannot read directory locked"):
            build_markdown(self.source, self.work_dir / "x.md", "x", False, False, [], None)
        stderr = io.StringIO()
        argv = ["flat-pack", str(self.source), str(self.archive)]
        with patch.object(sys, "argv", argv), redirect_stderr(stderr):
            self.assertEqual(pack_main(), 1)
        self.assertIn("error: [Errno 13] cannot read directory locked", stderr.getvalue())
        self.assertFalse(self.archive.exists())


class AtomicOutputTests(PackTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.source / "a.txt").write_text("a\n")

    def assert_no_staging_left(self, directory: Path) -> None:
        self.assertEqual([p.name for p in directory.iterdir() if "flat-pack-" in p.name], [])

    @NEEDS_UNPRIVILEGED_POSIX
    def test_invalid_name_preserves_writable_output_in_read_only_directory(self) -> None:
        (self.source / r"bad\name").touch()
        ro = self.work_dir / "ro"
        ro.mkdir()
        output = ro / "out.jsonl"
        output.write_bytes(b"previous")
        ro.chmod(0o555)
        try:
            with self.assertRaisesRegex(ValueError, "unsupported backslash"):
                pack(self.source, output)
            self.assertEqual(output.read_bytes(), b"previous")
        finally:
            ro.chmod(0o755)

    def test_fallback_copy_refuses_a_replaced_output(self) -> None:
        from flat_packager._output import atomic_output

        self.archive.write_bytes(b"previous")
        stage = self.work_dir / "stage"
        stage.mkdir()
        with patch("tempfile.mkdtemp", side_effect=[PermissionError(), str(stage)]):
            with self.assertRaisesRegex(OSError, "output changed while packing"):
                with atomic_output(self.archive) as staged:
                    staged.write_bytes(b"archive")
                    self.archive.rename(self.work_dir / "old")
                    self.archive.write_bytes(b"other")
        self.assertEqual(self.archive.read_bytes(), b"other")
        self.assertEqual((self.work_dir / "old").read_bytes(), b"previous")
        self.assertFalse(stage.exists())

    def test_failed_pack_keeps_the_previous_archive(self) -> None:
        (self.source / ".env").write_text("TOKEN=x\n")
        self.archive.write_text("previous archive\n")
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, "secret"):
            pack(self.source, self.archive, fail_on_secrets=True)
        self.assertEqual(self.archive.read_text(), "previous archive\n")
        self.assert_no_staging_left(self.work_dir)

    def test_interrupted_pack_keeps_the_previous_archive(self) -> None:
        self.archive.write_text("previous archive\n")
        with patch("flat_packager.pack.emit_file_records", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                pack(self.source, self.archive)
        self.assertEqual(self.archive.read_text(), "previous archive\n")
        self.assert_no_staging_left(self.work_dir)

    def test_failed_markdown_export_keeps_the_previous_file(self) -> None:
        from flat_packager.markdown import build_markdown

        output = self.work_dir / "out.md"
        output.write_text("previous export\n")
        with patch("flat_packager.markdown.write_file_body", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                build_markdown(self.source, output, "x", False, False, [], None)
        self.assertEqual(output.read_text(), "previous export\n")
        self.assert_no_staging_left(self.work_dir)

    def test_output_inside_the_source_tree_does_not_pack_itself(self) -> None:
        (self.source / "sub").mkdir()
        (self.source / "sub" / "b.txt").write_text("b\n")
        output = self.source / "sub" / "out.flat.txt"
        for _ in range(2):  # the second run also replaces an existing archive
            pack(self.source, output)
            self.assertEqual(
                set(archive_paths(output)), {"a.txt", "sub", "sub/b.txt"}, archive_paths(output)
            )
        self.assert_no_staging_left(self.source / "sub")

    def test_user_directory_named_like_staging_is_packed(self) -> None:
        output = self.source / "out.flat.txt"
        lookalike = self.source / ".out.flat.txt.flat-pack-results"
        lookalike.mkdir()
        (lookalike / "important.txt").write_text("keep me\n")
        pack(self.source, output)
        self.assertIn(".out.flat.txt.flat-pack-results/important.txt", archive_paths(output))

    @unittest.skipIf(os.name == "nt", "needs POSIX symlinks")
    def test_compression_follows_the_requested_name_not_the_symlink_target(self) -> None:
        for link_name, target_name, gzipped in (
            ("archive.gz", "actual", True),
            ("plain.txt", "actual.gz", False),
        ):
            with self.subTest(link=link_name):
                target = self.work_dir / target_name
                target.write_text("old\n")
                link = self.work_dir / link_name
                link.symlink_to(target)
                pack(self.source, link)
                self.assertEqual(target.read_bytes()[:2] == b"\x1f\x8b", gzipped)
                self.assertIn("a.txt", archive_paths(target))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_existing_mode_is_kept_and_new_files_follow_the_umask(self) -> None:
        self.archive.write_text("old\n")
        self.archive.chmod(0o640)
        pack(self.source, self.archive)
        self.assertEqual(stat.S_IMODE(self.archive.stat().st_mode), 0o640)

        umask = os.umask(0o027)
        try:
            fresh = self.work_dir / "fresh.flat.txt"
            pack(self.source, fresh)
        finally:
            os.umask(umask)
        self.assertEqual(stat.S_IMODE(fresh.stat().st_mode), 0o640)

    @unittest.skipIf(os.name == "nt", "needs POSIX symlinks")
    def test_symlinked_output_is_written_through(self) -> None:
        real = self.work_dir / "real.flat.txt"
        real.write_text("old\n")
        self.archive.symlink_to(real)
        pack(self.source, self.archive)
        self.assertTrue(self.archive.is_symlink())
        self.assertIn("a.txt", archive_paths(real))

    def test_gzip_header_records_the_real_name(self) -> None:
        output = self.work_dir / "out.flat.txt.gz"
        pack(self.source, output)
        data = output.read_bytes()
        self.assertTrue(data[3] & 0x08, "FNAME flag")
        self.assertEqual(data[10 : data.index(b"\0", 10)], b"out.flat.txt")
        self.assertIn("a.txt", archive_paths(output))


class JsonLineTests(unittest.TestCase):
    def test_line_with_base64_content_matches_plain_encoding(self) -> None:
        from flat_packager.archive import encode_json_line, encode_json_line_with_content

        b64 = "AAECAwQF+/8="
        for payload in (
            {"type": "chunk", "path": "a/b c.bin", "index": 3, "size": 6, "sha256": "ab"},
            {
                "type": "file",
                "path": "x\u00e9\n",
                "mode": 420,
                "size": 6,
                "sha256": "ab",
                "encoding": "base64",
            },
        ):
            with self.subTest(payload=payload["type"]):
                self.assertEqual(
                    encode_json_line_with_content(payload, b64),
                    encode_json_line({**payload, "content": b64}),
                )


if __name__ == "__main__":
    unittest.main()
