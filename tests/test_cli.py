"""Unit tests for the OpenZenless CLI argument parser and version flag."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from openzenless import __version__
from openzenless.cli import build_parser


class TestCliParser(unittest.TestCase):
    def test_version_flag(self):
        repo_root = Path(__file__).resolve().parent.parent
        res = subprocess.run(
            [sys.executable, str(repo_root / "openzenless.py"), "--version"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn(__version__, res.stdout + res.stderr)

    def test_subcommands_and_export_flags(self):
        p = build_parser()
        args_idx = p.parse_args(["index", "--validate"])
        self.assertEqual(args_idx.cmd, "index")
        self.assertTrue(args_idx.validate)

        args_exp = p.parse_args([
            "export", "data", "--name", "subtitles", "--no-cdn-pull", "--cdn-region", "cn",
        ])
        self.assertEqual(args_exp.cmd, "export")
        self.assertEqual(args_exp.scope, "data")
        self.assertEqual(args_exp.name, "subtitles")
        self.assertTrue(args_exp.no_cdn_pull)
        self.assertEqual(args_exp.cdn_region, "cn")

        args_cdn = p.parse_args(["download-pc", "--target", "Avatar_Female_Size03_Sunbringer"])
        self.assertEqual(args_cdn.cmd, "download-pc")
        self.assertEqual(args_cdn.target, "Avatar_Female_Size03_Sunbringer")


if __name__ == "__main__":
    unittest.main()
