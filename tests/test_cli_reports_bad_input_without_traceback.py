"""Bad input ends in one `[-]` line and exit 1, never in a Python traceback."""

import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from knowledge_builder.processors.pdf import process_pdf
from knowledge_builder.processors.video import process_video
from tests.skill_support import REPO

ENV = {**os.environ, "PYTHONPATH": str(REPO / "src"), "PYTHONDONTWRITEBYTECODE": "1"}


def cli(*args):
    return subprocess.run([sys.executable, "-m", "knowledge_builder.cli", *map(str, args)],
                          capture_output=True, text=True, env=ENV, timeout=60)


def closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class TestBadInput(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def assert_one_line(self, done, needle):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertIn(needle, done.stdout + done.stderr)

    def test_ingest(self):
        folder = self.tmp / "folder.png"
        folder.mkdir()
        for target, needle in (
            (self.tmp / "none.pdf", "none.pdf"),
            (self.tmp / "none.png", "none.png"),
            (self.tmp / "none.mp4", "none.mp4"),
            (folder, "folder.png"),
            (f"http://127.0.0.1:{closed_port()}/a", "non-public"),
            ("http://127.0.0.1:notaport/a", "notaport"),
            ("http://[::1/a", "IPv6"),
        ):
            with self.subTest(target=str(target)):
                self.assert_one_line(cli("ingest", target), needle)

    def test_freeze(self):
        self.assertEqual(cli("run", "init", "--root", self.tmp, "--id", "r", "--budget", "5").returncode, 0)
        for url, needle in (("http://[::1/a", "IPv6"), ("http://127.0.0.1:notaport/a", "notaport"), (f"http://127.0.0.1:{closed_port()}/a", "non-public")):
            with self.subTest(url=url):
                self.assert_one_line(cli("ingest", "--freeze", url, "--root", self.tmp, "--run", "r", "--stem", "a"), needle)

    def test_lint(self):
        latin = self.tmp / "latin.md"
        latin.write_bytes("## Purpose\ncafé\n".encode("latin-1"))
        self.assert_one_line(cli("lint", self.tmp), str(self.tmp))
        self.assert_one_line(cli("lint", latin), "UTF-8")

    def test_reader_that_closes_the_pipe_early(self):
        """`query ... | head -1` on a large pack. The exit code must not claim success."""
        code = (
            "import sys; from knowledge_builder import cli\n"
            "def flood(args):\n    print('x' * 200000)\n    sys.exit(0)\n"
            "cli.cmd_lint = flood\nsys.argv = ['kb', 'lint', 'any']\ncli.main()\n"
        )
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
        child.stdout.read(1)
        child.stdout.close()
        err = child.stderr.read().decode()
        child.stderr.close()
        self.assertEqual((child.wait(timeout=60), err), (1, ""))


class TestExtractorErrorsNameTheCause(unittest.TestCase):
    def run_with(self, module, process, error, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.bin"
            source.write_bytes(b"not a real file")
            extra = {name: Path(tmp) / value for name, value in kwargs.items()}
            with patch(f"knowledge_builder.processors.{module}.subprocess.run", side_effect=error):
                with self.assertRaises(RuntimeError) as caught:
                    process(source, **extra)
        return str(caught.exception)

    def test_missing_program_and_unreadable_file_read_differently(self):
        for module, process, program, kwargs in (
            ("pdf", process_pdf, "pdftotext", {}), ("video", process_video, "ffmpeg", {"output_dir": "out"}),
        ):
            with self.subTest(program=program):
                missing = self.run_with(module, process, FileNotFoundError(2, "No such file"), **kwargs)
                self.assertIn(f"{program} is not installed", missing)
                broken = subprocess.CalledProcessError(1, [program], stderr="noise\nMay not be a PDF or MP4 file\n")
                for error in (broken, subprocess.CalledProcessError(1, [program], stderr=broken.stderr.encode())):
                    failed = self.run_with(module, process, error, **kwargs)
                    self.assertIn(f"{program} could not read", failed)
                    self.assertIn("input.bin", failed)
                    self.assertIn("May not be a PDF or MP4 file", failed)
                    self.assertNotIn("not installed", failed)


if __name__ == "__main__":
    unittest.main()
