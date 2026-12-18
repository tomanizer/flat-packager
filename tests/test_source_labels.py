"""Check source metadata independently of the URL passed to git."""

from __future__ import annotations

import errno
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

from flat_packager import build_archive
from flat_packager.inspect import main as inspect
from flat_packager.markdown import build_markdown
from flat_packager.pack import _prepare_source, repo_name_from_source
from flat_packager.pack import main as pack

MARKER = "SYNTHETIC44"
URL = f"https://user:{MARKER}@example.invalid/org/widgets.git?signature={MARKER}#{MARKER}"
LABEL = "https://example.invalid/org/widgets.git"
AMBIGUOUS_URLS = {
    f"{scheme}://{user}host.invalid/widgets.git": "remote"
    for scheme in ("ssh", "git+ssh", "ssh+git")
    for user in (f"{MARKER}#EXT#@", f"{MARKER}?EXT@", f"{MARKER}%40")
}


class SourceLabelTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "widgets"
        self.root.mkdir()
        self.output = Path(temp.name) / "output"

    def test_clone_url_is_private_to_git(self) -> None:
        def clone(command, **kwargs):
            if command[:2] != ["git", "clone"]:
                return subprocess.CompletedProcess(command, 1, stdout=b"")
            self.assertEqual(command[-2], source)
            if MARKER in source:
                self.assertEqual(kwargs.get("stdout"), subprocess.DEVNULL)
                self.assertEqual(kwargs.get("stderr"), subprocess.DEVNULL)
            checkout = Path(command[-1])
            checkout.mkdir()
            (checkout / "hello.txt").write_text("hello")
            return subprocess.CompletedProcess(command, 0)

        scp_url = "git@example.invalid:org/widgets.git"
        cases = {
            URL: LABEL,
            **AMBIGUOUS_URLS,
            f"https://{MARKER}@example.invalid/org/widgets.git": LABEL,
            f"{scp_url}?signature={MARKER}": scp_url,
            f"{scp_url}?sig={MARKER}@host:query": scp_url,
            f"{MARKER}#EXT#@host.invalid:widgets.git?sig={MARKER}.git": "host.invalid:widgets.git",
            f"{MARKER}?EXT@host.invalid:widgets.git#{MARKER}.git": "host.invalid:widgets.git",
            f"host:org/widgets.git?sig={MARKER}.git": "host:org/widgets.git",
            f"{MARKER}@example.invalid:widgets.git": "example.invalid:widgets.git",
            rf"WIN\{MARKER}@host.invalid:org/widgets.git": "host.invalid:org/widgets.git",
            "git@[::1]:widgets.git": "git@[::1]:widgets.git",
            f"{MARKER}@[::1]:widgets.git": "[::1]:widgets.git",
            f"x:org/widgets.git?signature={MARKER}.git": "x:org/widgets.git",
            f"X:/org/widgets.git?signature={MARKER}.git": "X:/org/widgets.git",
        }
        if os.name != "nt":
            cases[f"D:widgets.git#{MARKER}.git"] = "D:widgets.git"
            cases[f"d:/widgets.git#{MARKER}.git"] = "d:/widgets.git"
        for source, expected in cases.items():
            for fmt in ("jsonl", "markdown"):
                with self.subTest(source=source, fmt=fmt):
                    args = ["flat-pack", source, str(self.output), "--output-format", fmt]
                    diagnostics = io.StringIO()
                    with (
                        patch("sys.argv", args),
                        patch("subprocess.run", side_effect=clone),
                        redirect_stdout(diagnostics),
                        redirect_stderr(diagnostics),
                    ):
                        self.assertEqual(pack(), 0)
                    self.assertNotIn(MARKER, diagnostics.getvalue())
                    data = self.output.read_text(encoding="utf-8")
                    self.assertNotIn(MARKER, data)
                    self.assertIn("hello.txt", data)
                    root_name = "remote" if expected == "remote" else "widgets"
                    if fmt == "markdown":
                        self.assertIn(f"# {root_name}\n", data)
                        self.assertIn(f"- Source: `{expected}`", data)
                        continue
                    header = json.loads(data.splitlines()[0])
                    self.assertEqual(header["source"], expected)
                    self.assertEqual(header["root_name"], root_name)
                    for flags in ([], ["--json"]):
                        args = ["flat-inspect", str(self.output), *flags]
                        with patch("sys.argv", args), redirect_stdout(io.StringIO()) as output:
                            self.assertEqual(inspect(), 0)
                        self.assertIn(expected, output.getvalue())
                        self.assertNotIn(MARKER, output.getvalue())

    def test_clone_destination_stays_inside_temporary_directory(self) -> None:
        windows_root = PureWindowsPath("C:/temporary/clone")
        for source in (
            "host:D:other.git",
            "git@host:D:other.git",
            "https://example.invalid/org/D:other.git",
        ):
            with self.subTest(source=source):
                name = repo_name_from_source(source)
                self.assertEqual(windows_root / name, windows_root / "repo")
                with (
                    patch("tempfile.mkdtemp", return_value=str(self.root)),
                    patch("subprocess.run") as run,
                ):
                    _prepare_source(source)
                self.assertEqual(Path(run.call_args.args[0][-1]), self.root / "repo")

    def test_sensitive_clone_failure_does_not_forward_git_output(self) -> None:
        failure = subprocess.CalledProcessError(9, ["git", "clone", URL], URL, URL)
        with (
            patch("sys.argv", ["flat-pack", URL, str(self.output)]),
            patch("subprocess.run", side_effect=failure) as run,
            self.assertRaisesRegex(SystemExit, "^git clone failed with exit code 9$"),
        ):
            pack()
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertFalse(self.output.exists())

    def test_source_errors_do_not_echo_private_labels(self) -> None:
        for source in (
            f"gh:bad?sig={MARKER}",
            f"git://{MARKER}@example.invalid/repo",
            f"host:org/widgets.git?access_token={MARKER}",
            rf"WIN\{MARKER}@host.invalid:org/widgets",
            f"x:org/widgets?signature={MARKER}",
            f"X:/org/widgets?signature={MARKER}",
            f"{MARKER}#EXT#@host.invalid:widgets?sig={MARKER}",
            f"{MARKER}?EXT@host.invalid:widgets#{MARKER}",
        ):
            with (
                self.subTest(source=source),
                patch("subprocess.run") as run,
                self.assertRaises(SystemExit) as failure,
            ):
                _prepare_source(source)
            run.assert_not_called()
            self.assertNotIn(MARKER, str(failure.exception))

        error = PermissionError(errno.EACCES, "permission denied", URL)
        with (
            patch.object(Path, "exists", side_effect=error),
            self.assertRaises(SystemExit) as failure,
        ):
            _prepare_source(URL)
        self.assertNotIn(MARKER, str(failure.exception))
        self.assertIn(LABEL, str(failure.exception))

        local_error = PermissionError(errno.EACCES, "permission denied", "local")
        with (
            patch.object(Path, "exists", side_effect=local_error),
            self.assertRaises(PermissionError),
        ):
            _prepare_source("local")

    def test_long_url_is_still_passed_to_git(self) -> None:
        error = OSError(errno.ENAMETOOLONG, "name too long", URL)
        with (
            patch.object(Path, "exists", side_effect=error),
            patch("subprocess.run", side_effect=FileNotFoundError) as run,
            self.assertRaisesRegex(SystemExit, "git is required"),
        ):
            _prepare_source(URL)
        self.assertEqual(run.call_args.args[0][-2], URL)

    def test_existing_local_directories_take_precedence(self) -> None:
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        names = ["git@local#project"]
        if os.name != "nt":
            Path("local#draft").mkdir()
            Path("git@alias#draft").symlink_to("local#draft")
            names.extend(
                [
                    "gh:owner/repo?draft",
                    "/" + str(Path.cwd() / "local#draft"),
                    "git@alias#draft",
                    "D:widgets#draft",
                ]
            )
        for name in names:
            with self.subTest(name=name):
                Path(name).mkdir(parents=True, exist_ok=True)
                with (
                    patch("sys.argv", ["flat-pack", name, str(self.output), "--no-gitignore"]),
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(pack(), 0)
                header = json.loads(self.output.read_text(encoding="utf-8").splitlines()[0])
                self.assertEqual(header["source"], name)
                build_markdown(Path(name), self.output, name, False, False, [], None)
                self.assertIn(f"- Source: `{name}`", self.output.read_text(encoding="utf-8"))

    def test_writers_sanitise_remote_labels_and_preserve_local_paths(self) -> None:
        cases = {
            URL: LABEL,
            **AMBIGUOUS_URLS,
            f"file:///tmp/widgets.git?signature={MARKER}#{MARKER}": "file:///tmp/widgets.git",
            f"ssh://{MARKER}@[::1]:22/org/widgets.git": "ssh://[::1]:22/org/widgets.git",
            f"https://example.invalid/org/widgets.git?unknown={MARKER}": LABEL,
            f"{LABEL}?target={MARKER}@host:port": LABEL,
            f"host:widgets.git?target={MARKER}@other:port": "host:widgets.git",
            f"{MARKER}?EXT@host:widgets.git?token={MARKER}": "host:widgets.git",
            f"{MARKER}#EXT#@host:widgets.git?token={MARKER}": "host:widgets.git",
            f"https://example.invalid/org/widgets.git#{MARKER}": LABEL,
            f"https://{MARKER}@[bad/org/widgets.git": "remote",
            f"https://?sig={MARKER}": "remote",
            "https://user:p%40ss@host.invalid/widgets.git": "https://host.invalid/widgets.git",
            f"ssh://host.invalid?signature={MARKER}": "ssh://host.invalid",
            f"https://{MARKER}#EXT#@example.invalid/org/widgets.git": "remote",
            f"git://{MARKER}?EXT@example.invalid/org/widgets.git": "remote",
            f"//{MARKER}%40host.invalid/widgets.git": "remote",
            f"ssh://{MARKER}#EXT#%40host.invalid/widgets.git": "remote",
            f"ssh://{MARKER}%2Fhost.invalid/widgets.git": "remote",
            f"ssh://{MARKER}%2fuser@host.invalid/widgets.git": "remote",
            f"ssh://{MARKER}\thost.invalid/widgets.git": "remote",
            rf"ssh://{MARKER}\host.invalid/widgets.git": "remote",
            f"ssh://host.invalid:{MARKER}/widgets.git": "remote",
            f"ssh://[::1]{MARKER}/widgets.git": "remote",
            f"ssh://{MARKER} host/widgets.git": "remote",
            f"ssh://{MARKER}:/widgets.git": "remote",
            f"git@[::1]#{MARKER}": "git@[::1]",
            f"git@host?key={MARKER}:value": "remote",
            f"git@host?key=user@other:{MARKER}": "remote",
            f"{MARKER}@example.invalid:org/widgets.git": "example.invalid:org/widgets.git",
            f"host:org/widgets.git?access_token={MARKER}": "host:org/widgets.git",
            f"host:org/widgets.git#{MARKER}": "host:org/widgets.git",
            "gh:owner/repo": "gh:owner/repo",
            "owner/repo": "owner/repo",
            "/home/user@work/widgets?#": "/home/user@work/widgets?#",
            "///tmp/local?draft": "///tmp/local?draft",
            "C:/local#draft": "C:/local#draft",
            r"D:\widgets#draft": r"D:\widgets#draft",
            "D:widgets#draft": "D:widgets#draft" if os.name == "nt" else "D:widgets",
            rf"WIN\{MARKER}@host.invalid:org/widgets.git": "host.invalid:org/widgets.git",
            f"x:org/widgets.git?signature={MARKER}": "x:org/widgets.git",
            f"X:/org/widgets.git?signature={MARKER}": "X:/org/widgets.git",
            r"C:\src\user@work\widgets": r"C:\src\user@work\widgets",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                build_archive(
                    self.root,
                    self.output,
                    source,
                    format_version=1,
                    text_encoding="auto",
                    respect_gitignore=False,
                )
                header = json.loads(self.output.read_text(encoding="utf-8").splitlines()[0])
                self.assertEqual(header["source"], expected)
                build_markdown(self.root, self.output, source, False, False, [], None)
                self.assertIn(f"- Source: `{expected}`", self.output.read_text(encoding="utf-8"))
