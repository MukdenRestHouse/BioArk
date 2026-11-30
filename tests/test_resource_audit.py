import csv
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import audit_resource_urls


class ResourceAuditProgressTests(unittest.TestCase):
    def test_run_audit_reports_progress_and_writes_final_report(self):
        rows = [
            (f"id-{index}", f"resource-{index}", f"https://example{index}.org")
            for index in range(4)
        ]
        output = io.StringIO()

        def fake_check(row):
            time.sleep(0.02)
            return {
                "resource_id": row[0],
                "resource_name": row[1],
                "original_url": row[2],
                "url_status": "reachable",
                "http_status": 200,
                "final_url": row[2],
                "content_type": "text/html",
                "method": "HEAD",
                "error": "",
                "checked_at": "2026-11-13T00:00:00+00:00",
            }

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "audit.csv"
            progress_report = Path(directory) / "audit.progress.csv"
            with (
                patch.object(audit_resource_urls, "check", side_effect=fake_check),
                patch.object(audit_resource_urls, "CHECKPOINT_INTERVAL", 2),
            ):
                results = audit_resource_urls.run_audit(
                    rows,
                    report=report,
                    workers=2,
                    progress_interval=0.01,
                    output=output,
                    progress_report=progress_report,
                )

            self.assertEqual(len(results), len(rows))
            self.assertTrue(report.exists())
            self.assertFalse(progress_report.exists())
            with report.open(encoding="utf-8-sig", newline="") as file:
                report_rows = list(csv.DictReader(file))
            self.assertEqual(len(report_rows), len(rows))

        progress = output.getvalue()
        self.assertIn("[AUDIT]", progress)
        self.assertIn("[PROGRESS]", progress)
        self.assertIn("0m ", progress)
        self.assertIn("最近完成：resource-", progress)
        self.assertIn("[DONE]", progress)
        self.assertIn("4/4", progress)

    def test_run_audit_records_unexpected_worker_errors_and_continues(self):
        rows = [
            ("id-1", "broken-resource", "https://broken.example"),
            ("id-2", "good-resource", "https://good.example"),
        ]
        output = io.StringIO()

        def fake_check(row):
            if row[0] == "id-1":
                raise RuntimeError("unexpected worker failure")
            return {
                "resource_id": row[0],
                "resource_name": row[1],
                "original_url": row[2],
                "url_status": "reachable",
                "http_status": 200,
                "final_url": row[2],
                "content_type": "text/html",
                "method": "HEAD",
                "error": "",
                "checked_at": "2026-11-13T00:00:00+00:00",
            }

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "audit.csv"
            with patch.object(audit_resource_urls, "check", side_effect=fake_check):
                results = audit_resource_urls.run_audit(
                    rows,
                    report=report,
                    workers=1,
                    output=output,
                )

            self.assertEqual(
                [result["url_status"] for result in results],
                ["audit_error", "reachable"],
            )
            with report.open(encoding="utf-8-sig", newline="") as file:
                self.assertEqual(len(list(csv.DictReader(file))), 2)

    def test_interruption_preserves_a_partial_checkpoint(self):
        output = io.StringIO()
        rows = [("id-1", "resource", "https://example.org")]

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "audit.csv"
            progress_report = Path(directory) / "audit.progress.csv"
            with (
                patch.object(audit_resource_urls, "check", return_value={}),
                patch.object(audit_resource_urls, "wait", side_effect=KeyboardInterrupt),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    audit_resource_urls.run_audit(
                        rows,
                        report=report,
                        workers=1,
                        output=output,
                        progress_report=progress_report,
                    )

            self.assertTrue(progress_report.exists())
            self.assertFalse(report.exists())
            self.assertIn("已中断", output.getvalue())


if __name__ == "__main__":
    unittest.main()
