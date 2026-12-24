from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pack import add_conflict

from flat_packager.markdown import build_markdown, fence_for, language_for
from flat_packager.unpack import restore_archive


def render(root: Path, output: Path, **kwargs) -> str:
    options = {
        "source_label": str(root),
        "tracked_only": False,
        "include_git": False,
        "exclude_patterns": [],
        "max_file_bytes": None,
    }
    options.update(kwargs)
    build_markdown(root=root, output_path=output, **options)
    return output.read_text(encoding="utf-8")


class MarkdownTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-md-test-"))
        self.source = self.work_dir / "demo"
        self.source.mkdir()
        self.output = self.work_dir / "demo.md"

    def tearDown(self) -> None:
        shutil.rmtree(self.work_dir, ignore_errors=True)


class MarkdownOutputTests(MarkdownTestCase):
    def test_tree_and_fenced_bodies(self) -> None:
        (self.source / "src").mkdir()
        (self.source / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.source / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.source / "empty").mkdir()

        text = render(self.source, self.output)

        self.assertTrue(text.startswith("<!-- flat-pack markdown export"))
        self.assertIn("# demo\n", text)
        tree = text.split("## File tree", 1)[1].split("## Files", 1)[0]
        self.assertIn("demo/\n", tree)
        self.assertIn("├── empty/\n", tree)
        self.assertIn("├── src/\n", tree)
        self.assertIn("│   └── app.py\n", tree)
        self.assertIn("└── README.md\n", tree)
        self.assertIn("### `src/app.py`\n\n```python\nprint('hi')\n```\n", text)
        self.assertIn("### `README.md`\n\n```markdown\n# Demo\n```\n", text)
        self.assertLess(text.index("### `README.md`"), text.index("### `src/app.py`"))

    def test_backtick_fences_are_quoted_safely(self) -> None:
        body = "Example:\n\n```python\nx = 1\n```\n\nand ````four```` too\n"
        (self.source / "doc.md").write_text(body, encoding="utf-8")
        text = render(self.source, self.output)
        self.assertIn("`````markdown\n" + body + "`````\n", text)

    def test_file_without_trailing_newline(self) -> None:
        (self.source / "a.txt").write_text("no newline", encoding="utf-8")
        text = render(self.source, self.output)
        self.assertIn("```text\nno newline\n```\n", text)

    def test_binaries_are_summarised_not_included(self) -> None:
        data = b"\x89PNG\r\n\x1a\n\x00\x00binary"
        (self.source / "logo.png").write_bytes(data)
        (self.source / "latin1.txt").write_bytes(b"caf\xe9\n")
        text = render(self.source, self.output)
        self.assertNotIn("### `logo.png`", text)
        self.assertNotIn("PNG", text.split("## Binary files", 1)[0].split("## Files", 1)[1])
        summary = text.split("## Binary files", 1)[1]
        self.assertIn("`logo.png`", summary)
        self.assertIn(f"{len(data)} bytes", summary)
        import hashlib

        self.assertIn(hashlib.sha256(data).hexdigest(), summary)
        self.assertIn("`latin1.txt`", summary)

    def test_large_text_files_are_summarised(self) -> None:
        (self.source / "big.log").write_text("x\n" * 1000, encoding="utf-8")
        text = render(self.source, self.output, max_inline_text_bytes=100)
        self.assertNotIn("### `big.log`", text)
        self.assertIn("`big.log`", text.split("## Binary files", 1)[1])
        self.assertIn("text, larger than", text)

    def test_symlinks_are_shown_in_tree(self) -> None:
        (self.source / "README.md").write_text("r\n")
        (self.source / "docs").symlink_to("README.md")
        text = render(self.source, self.output)
        self.assertIn("docs -> README.md", text)

    def test_default_excludes_apply_and_are_reported(self) -> None:
        (self.source / "node_modules" / "dep").mkdir(parents=True)
        (self.source / "node_modules" / "dep" / "index.js").write_text("x\n")
        (self.source / "pkg" / "dist").mkdir(parents=True)
        (self.source / "pkg" / "dist" / "out.js").write_text("y\n")
        (self.source / "package-lock.json").write_text("{}\n")
        (self.source / "app.min.js").write_text("z\n")
        (self.source / "app.js").write_text("ok\n")

        text = render(self.source, self.output)
        self.assertIn("### `app.js`", text)
        for name in ("index.js", "out.js", "package-lock.json", "app.min.js"):
            self.assertNotIn(f"{name}`\n\n```", text)
        skipped = text.split("## Skipped by default excludes", 1)[1]
        for entry in ("`node_modules/`", "`pkg/dist/`", "`package-lock.json`", "`app.min.js`"):
            self.assertIn(entry, skipped)
        self.assertNotIn("index.js", skipped)

    def test_no_default_excludes(self) -> None:
        (self.source / "package-lock.json").write_text("{}\n")
        text = render(self.source, self.output, default_excludes=False)
        self.assertIn("### `package-lock.json`", text)
        self.assertNotIn("## Skipped by default excludes", text)

    def test_default_excludes_are_not_used_by_jsonl(self) -> None:
        from flat_packager.archive import read_json_lines
        from flat_packager.pack import build_archive

        (self.source / "package-lock.json").write_text("{}\n")
        archive = self.work_dir / "out.txt"
        build_archive(
            root=self.source,
            output_path=archive,
            source_label="x",
            text_encoding="base64",
            respect_gitignore=False,
        )
        paths = {r.get("path") for _l, r in read_json_lines(archive)}
        self.assertIn("package-lock.json", paths)

    def test_secret_warning_applies(self) -> None:
        (self.source / ".env").write_text("TOKEN=1\n")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            render(self.source, self.output)
        self.assertIn("likely secret file: .env", stderr.getvalue())
        with redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
            render(self.source, self.work_dir / "x.md", fail_on_secrets=True)
        self.assertFalse((self.work_dir / "x.md").exists())

    def test_include_and_subdir_apply(self) -> None:
        (self.source / "src").mkdir()
        (self.source / "src" / "a.py").write_text("a\n")
        (self.source / "src" / "b.txt").write_text("b\n")
        (self.source / "other.py").write_text("o\n")
        text = render(self.source, self.output, subdir="src", include_patterns=["*.py"])
        self.assertIn("### `src/a.py`", text)
        self.assertNotIn("b.txt", text)
        self.assertNotIn("other.py", text)


class HelperTests(unittest.TestCase):
    def test_fence_is_longer_than_any_backtick_run(self) -> None:
        self.assertEqual(fence_for("no ticks"), "```")
        self.assertEqual(fence_for("a ``` b"), "````")
        self.assertEqual(fence_for("``````"), "```````")
        self.assertEqual(fence_for("~~~"), "```")

    def test_language_hints(self) -> None:
        self.assertEqual(language_for("a/b.py"), "python")
        self.assertEqual(language_for("x.tsx"), "tsx")
        self.assertEqual(language_for("Dockerfile"), "dockerfile")
        self.assertEqual(language_for("Makefile"), "makefile")
        self.assertEqual(language_for("notes"), "text")


class MarkdownCliTests(MarkdownTestCase):
    def test_cli_output_format_markdown(self) -> None:
        from flat_packager.pack import main as pack_main

        (self.source / "a.py").write_text("x = 1\n")
        argv = ["flat-pack", str(self.source), str(self.output), "--output-format", "markdown"]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(pack_main(), 0)
        self.assertIn("### `a.py`", self.output.read_text())
        self.assertIn("markdown", out.getvalue())

    def test_markdown_export_is_rejected_by_restore_tools(self) -> None:
        (self.source / "a.py").write_text("x = 1\n")
        render(self.source, self.output)
        with self.assertRaisesRegex(ValueError, "Markdown export.*cannot be restored"):
            restore_archive(
                archive_path=self.output,
                output_dir=self.work_dir / "restored",
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )
        self.assertFalse((self.work_dir / "restored").exists())

        for command in ("flat_packager.inspect", "flat_packager.verify"):
            result = subprocess.run(
                [sys.executable, "-m", command, str(self.output)],
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
            )
            self.assertNotEqual(result.returncode, 0, command)
            self.assertIn("Markdown export", result.stderr, command)
            self.assertNotIn("Traceback", result.stderr, command)


class MarkdownSelectionTests(MarkdownTestCase):
    @unittest.skipIf(sys.platform == "darwin" or os.name == "nt", "filesystem requires UTF-8 names")
    def test_unselected_non_utf8_default_excluded_dir_does_not_break_output(self) -> None:
        (self.source / "keep.py").write_text("keep = 1\n", encoding="utf-8")
        try:
            bad = os.fsencode(self.source) + b"/caf\xe9"
            os.makedirs(bad + b"/node_modules/dep")
            with open(bad + b"/node_modules/dep/index.js", "wb") as handle:
                handle.write(b"x")
        except OSError as exc:
            self.skipTest(f"cannot create non-UTF-8 filename: {exc}")
        text = render(self.source, self.output, include_patterns=["*.py"])
        self.assertIn("keep.py", text)

    def test_nested_subdir_from_current_directory_keeps_root_relative_paths(self) -> None:
        subprocess.run(["git", "-C", str(self.source), "init", "-q"], check=True)
        (self.source / ".gitignore").write_text("/src/pkg/ignored.py\n")
        folder = self.source / "src" / "pkg"
        folder.mkdir(parents=True)
        (folder / "public.py").write_text("visible\n")
        (folder / "private.py").write_text("SYNTHETIC_PRIVATE\n")
        (folder / "ignored.py").write_text("SYNTHETIC_IGNORED\n")
        previous = Path.cwd()
        try:
            os.chdir(self.source)
            text = render(
                Path("."),
                self.output,
                subdir="src/pkg",
                respect_gitignore=True,
                include_patterns=["/src/pkg/*.py"],
                exclude_patterns=["/src/pkg/private.py"],
            )
        finally:
            os.chdir(previous)
        self.assertIn("### `src/pkg/public.py`", text)
        self.assertNotIn("private.py", text)
        self.assertNotIn("SYNTHETIC_PRIVATE", text)
        self.assertNotIn("ignored.py", text)
        self.assertNotIn("SYNTHETIC_IGNORED", text)

    def test_tracked_subdir_only_reports_skipped_paths_inside_it(self) -> None:
        for rel in ("src/app.py", "src/node_modules/dep.js", "node_modules/top.js"):
            path = self.source / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n")
        for command in (["init", "-q"], ["add", "."]):
            subprocess.run(["git", "-C", str(self.source), *command], check=True)
        text = render(self.source, self.output, tracked_only=True, subdir="src")
        skipped = text.split("## Skipped by default excludes", 1)[1]
        self.assertIn("`src/node_modules/`", skipped)
        self.assertNotIn("`node_modules/`", skipped)

    def test_tracked_conflict_leaves_output_alone_until_resolved(self) -> None:
        from flat_packager.pack import main as pack_main

        (self.source / "keep.txt").write_text("keep\n")
        (self.source / "conflict.txt").write_text("SYNTHETIC_CONFLICT\n")
        for command in (["init", "-q"], ["add", "keep.txt"]):
            subprocess.run(["git", "-C", str(self.source), *command], check=True)
        add_conflict(self.source, "conflict.txt")
        argv = ["flat-pack", str(self.source), str(self.output)]
        argv += ["--tracked-only", "--output-format", "markdown"]

        for previous in (None, b"previous export\n"):
            with self.subTest(previous=previous):
                if previous is not None:
                    self.output.write_bytes(previous)
                with (
                    patch.object(sys, "argv", argv),
                    redirect_stderr(io.StringIO()) as stderr,
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(pack_main(), 1)
                self.assertIn("conflict.txt", stderr.getvalue())
                self.assertNotIn("SYNTHETIC_CONFLICT", stderr.getvalue())
                if previous is None:
                    self.assertFalse(self.output.exists())
                else:
                    self.assertEqual(self.output.read_bytes(), previous)

        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        text = render(self.source, self.output, tracked_only=True)
        self.assertEqual(text.count("SYNTHETIC_CONFLICT"), 1)
        self.assertIn("- Files: 2\n", text)

    def test_conflict_in_a_default_exclude_does_not_block(self) -> None:
        (self.source / "keep.txt").write_text("keep\n")
        (self.source / "yarn.lock").write_text("SYNTHETIC_CONFLICT\n")
        for command in (["init", "-q"], ["add", "keep.txt"]):
            subprocess.run(["git", "-C", str(self.source), *command], check=True)
        add_conflict(self.source, "yarn.lock")

        text = render(self.source, self.output, tracked_only=True)
        self.assertIn("### `keep.txt`", text)
        self.assertNotIn("SYNTHETIC_CONFLICT", text)
        with self.assertRaisesRegex(ValueError, "yarn.lock"):
            render(self.source, self.output, tracked_only=True, default_excludes=False)

    def test_rejected_subdir_leaves_existing_output_alone(self) -> None:
        (self.source / ".git").mkdir()
        (self.source / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        self.output.write_text("previous export\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "--include-git"):
            render(self.source, self.output, subdir=".git")
        self.assertEqual(self.output.read_text(encoding="utf-8"), "previous export\n")

    def test_refused_export_leaves_existing_output_alone(self) -> None:
        (self.source / ".env").write_text("TOKEN=x\n", encoding="utf-8")
        (self.source / "a.py").write_text("a = 1\n", encoding="utf-8")
        self.output.write_text("previous export\n", encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "refusing to pack"):
                render(self.source, self.output, fail_on_secrets=True)
            with self.assertRaisesRegex(ValueError, "matched nothing"):
                render(self.source, self.output, include_patterns=["zz*"])
        self.assertEqual(self.output.read_text(encoding="utf-8"), "previous export\n")

    def test_subdir_inside_default_excluded_dir_is_an_error(self) -> None:
        (self.source / "build" / "x").mkdir(parents=True)
        (self.source / "build" / "x" / "a.py").write_text("a\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "--no-default-excludes"):
            render(self.source, self.output, subdir="build/x")
        text = render(self.source, self.output, subdir="build/x", default_excludes=False)
        self.assertIn("build/x/a.py", text)


if __name__ == "__main__":
    unittest.main()
