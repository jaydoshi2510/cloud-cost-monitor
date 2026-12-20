import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from cloud_cost_monitor.cli import main

SAMPLE = Path(__file__).resolve().parent.parent / "data" / "sample_billing.csv"

FLAT_CSV = (
    "date,service,environment,tag,cost_usd\n"
    + "".join(
        f"2026-10-{day:02d},compute,production,team=x,100.00\n" for day in range(1, 21)
    )
)


def run_cli(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class CliTests(unittest.TestCase):
    def test_sample_exits_nonzero_due_to_anomaly(self):
        code, out, _ = run_cli([str(SAMPLE), "--no-chart"])
        self.assertEqual(code, 1)
        self.assertIn("Anomalies detected:", out)
        self.assertIn("2026-11-15", out)
        self.assertIn("Total cost:", out)
        self.assertIn("Forecast:", out)

    def test_no_fail_on_anomaly_exits_zero(self):
        code, _, _ = run_cli([str(SAMPLE), "--no-chart", "--no-fail-on-anomaly"])
        self.assertEqual(code, 0)

    def test_high_threshold_exits_zero(self):
        code, out, _ = run_cli(
            [str(SAMPLE), "--no-chart", "--threshold-pct", "500",
             "--zscore-threshold", "999"]
        )
        self.assertEqual(code, 0)
        self.assertIn("none above threshold", out)

    def test_json_output_is_parseable(self):
        code, out, _ = run_cli([str(SAMPLE), "--json"])
        self.assertEqual(code, 1)  # anomalies still drive the exit code
        payload = json.loads(out)
        self.assertEqual(payload["date_range"]["days"], 60)
        self.assertTrue(payload["anomalies"])
        self.assertEqual(payload["cost_by_service"][0]["name"], "compute")

    def test_flat_data_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flat.csv"
            path.write_text(FLAT_CSV, encoding="utf-8")
            code, out, _ = run_cli([str(path), "--no-chart"])
        self.assertEqual(code, 0)
        self.assertIn("none above threshold", out)

    def test_missing_file_exits_2(self):
        code, _, err = run_cli(["/nonexistent/billing.csv"])
        self.assertEqual(code, 2)
        self.assertIn("error:", err)

    def test_chart_included_by_default(self):
        _, out, _ = run_cli([str(SAMPLE)])
        self.assertIn("Daily trend:", out)
        self.assertIn("2026-10-01 |", out)


if __name__ == "__main__":
    unittest.main()
