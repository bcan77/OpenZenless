"""Offline unit tests for automatic crash capture, redaction, GitHub URL building, and settings."""
from __future__ import annotations

import getpass
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openzenless import config as cfg, error_reporting


class TestErrorReporting(unittest.TestCase):
    def setUp(self):
        error_reporting._RECENT_FINGERPRINTS.clear()

    def test_sanitize_text_redacts_home_and_username(self):
        home = str(Path.home())
        user = os.environ.get("USER") or os.environ.get("USERNAME") or getpass.getuser()
        sample = f"Traceback: File {home}/Documents/secret.py -> /home/{user}/data and C:\\Users\\{user}\\file.txt"
        cleaned = error_reporting.sanitize_text(sample)
        self.assertNotIn(home, cleaned)
        self.assertIn("<HOME>", cleaned)
        if len(user) >= 3:
            self.assertNotIn(f"/home/{user}", cleaned)
            self.assertIn("<USER>", cleaned)

    def test_capture_deduplication_and_pruning(self):
        with tempfile.TemporaryDirectory() as td:
            rdir = Path(td)
            error_reporting.record_breadcrumb("Opened Basic tab")
            try:
                raise RuntimeError("synthetic boom")
            except RuntimeError as exc:
                rep1 = error_reporting.capture_error_report(exc_info=exc, context="unit", reports_dir=rdir)
                rep2 = error_reporting.capture_error_report(exc_info=exc, context="unit", reports_dir=rdir)
            self.assertFalse(rep1["deduplicated"])
            self.assertTrue(rep2["deduplicated"])
            self.assertTrue(Path(rep1["md_path"]).is_file())
            self.assertTrue(Path(rep1["json_path"]).is_file())
            self.assertIn("Opened Basic tab", rep1["markdown"])

            listed = error_reporting.list_crash_reports(reports_dir=rdir)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["id"], rep1["id"])

            # Verify pruning caps total stored report pairs
            for i in range(error_reporting.MAX_SAVED_REPORTS + 5):
                (rdir / f"report_20260101_{i:04d}.json").write_text("{}", encoding="utf-8")
                (rdir / f"report_20260101_{i:04d}.md").write_text("# r", encoding="utf-8")
            error_reporting._prune_old_reports(rdir)
            self.assertLessEqual(len(list(rdir.glob("report_*.json"))), error_reporting.MAX_SAVED_REPORTS)

            removed = error_reporting.clear_crash_reports(reports_dir=rdir)
            self.assertGreater(removed, 0)
            self.assertEqual(error_reporting.list_crash_reports(reports_dir=rdir), [])

    def test_build_github_issue_url_and_truncation(self):
        small = error_reporting.capture_error_report(
            title="Simple failure",
            message="Short message",
            context="unit",
            save=False,
        )
        url_small = error_reporting.build_github_issue_url(small)
        self.assertTrue(url_small.startswith(cfg.GITHUB_ISSUES_URL + "?"))
        self.assertIn("labels=bug%2Cauto-report", url_small)

        huge = {
            "id": "huge",
            "title": "Massive traceback",
            "context": "unit",
            "timestamp": "2026-12-02 00:00:00 UTC",
            "message": "fail",
            "traceback": "X" * 20000,
            "diagnostics": small["diagnostics"],
            "breadcrumbs": [],
        }
        huge["markdown"] = error_reporting.format_report_markdown(huge)
        url_huge = error_reporting.build_github_issue_url(huge)
        self.assertLessEqual(len(url_huge), error_reporting.MAX_GITHUB_URL_LEN)
        self.assertIn("Truncated", url_huge)

    def test_auto_error_reporting_config_and_env_override(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            with (
                mock.patch.object(cfg, "CONFIG_FILE", cfg_file),
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                os.environ.pop("OPENZENLESS_AUTO_ERROR_REPORT", None)
                self.assertTrue(cfg.is_auto_error_reporting_enabled())
                cfg.set_auto_error_reporting(False)
                self.assertFalse(cfg.is_auto_error_reporting_enabled())
                with mock.patch.dict(os.environ, {"OPENZENLESS_AUTO_ERROR_REPORT": "1"}):
                    self.assertTrue(cfg.is_auto_error_reporting_enabled())
                with mock.patch.dict(os.environ, {"OPENZENLESS_AUTO_ERROR_REPORT": "0"}):
                    self.assertFalse(cfg.is_auto_error_reporting_enabled())

    def test_install_global_error_hooks_captures_without_recursion(self):
        captured: list[dict] = []
        orig_sys = sys.excepthook
        try:
            with (
                mock.patch.object(cfg, "is_auto_error_reporting_enabled", return_value=True),
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(cfg, "CRASH_REPORTS_DIR", Path(td)),
                mock.patch.object(error_reporting, "_ORIG_SYS_EXCEPTHOOK", lambda *_a: None),
            ):
                error_reporting.install_global_error_hooks(on_report=captured.append, include_qt=False)
                try:
                    raise ValueError("unhandled test boom")
                except ValueError as exc:
                    sys.excepthook(type(exc), exc, exc.__traceback__)
                self.assertEqual(len(captured), 1)
                self.assertIn("ValueError", captured[0]["title"])
                self.assertTrue(Path(captured[0]["md_path"]).is_file())
        finally:
            sys.excepthook = orig_sys


if __name__ == "__main__":
    unittest.main()
