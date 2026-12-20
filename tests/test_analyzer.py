import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from cloud_cost_monitor import analyzer
from cloud_cost_monitor.analyzer import BillingRecord

SAMPLE = Path(__file__).resolve().parent.parent / "data" / "sample_billing.csv"


def make_records(daily_costs, service="compute", environment="production"):
    start = date(2026, 10, 1)
    return [
        BillingRecord(start + timedelta(days=i), service, environment, "", float(cost))
        for i, cost in enumerate(daily_costs)
    ]


class LoadRecordsTests(unittest.TestCase):
    def test_sample_loads_with_expected_shape(self):
        records = analyzer.load_records(SAMPLE)
        self.assertEqual(len(records), 900)  # 60 days x 5 services x 3 environments
        daily = analyzer.daily_totals(records)
        self.assertEqual(len(daily), 60)
        self.assertEqual(daily[0][0], date(2026, 10, 1))
        self.assertEqual(daily[-1][0], date(2026, 11, 29))

    def test_comment_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.csv"
            path.write_text(
                "# simulated\n"
                "date,service,environment,tag,cost_usd\n"
                "2026-10-01,compute,production,team=x,10.00\n",
                encoding="utf-8",
            )
            records = analyzer.load_records(path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].cost_usd, 10.0)

    def test_missing_column_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.csv"
            path.write_text("date,service,cost_usd\n2026-10-01,compute,10\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                analyzer.load_records(path)

    def test_invalid_row_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.csv"
            path.write_text(
                "date,service,environment,tag,cost_usd\n"
                "not-a-date,compute,production,,10\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                analyzer.load_records(path)


class BreakdownTests(unittest.TestCase):
    def setUp(self):
        self.records = analyzer.load_records(SAMPLE)

    def test_total_matches_monthly_sum(self):
        monthly = analyzer.cost_by_month(self.records)
        self.assertEqual(set(monthly), {"2026-10", "2026-11"})
        self.assertAlmostEqual(sum(monthly.values()), analyzer.total_cost(self.records), places=2)

    def test_service_shares_sum_to_100_and_compute_leads(self):
        by_service = analyzer.cost_by_service(self.records)
        self.assertAlmostEqual(sum(r["share_pct"] for r in by_service), 100.0, delta=0.1)
        self.assertEqual(by_service[0]["name"], "compute")
        self.assertGreater(by_service[0]["share_pct"], 50.0)

    def test_environment_shares_and_production_leads(self):
        by_env = analyzer.cost_by_environment(self.records)
        self.assertAlmostEqual(sum(r["share_pct"] for r in by_env), 100.0, delta=0.1)
        self.assertEqual(by_env[0]["name"], "production")

    def test_top_driver_is_compute_production(self):
        drivers = analyzer.top_cost_drivers(self.records, limit=5)
        self.assertEqual(len(drivers), 5)
        self.assertEqual(
            (drivers[0]["service"], drivers[0]["environment"]),
            ("compute", "production"),
        )
        shares = [d["share_pct"] for d in drivers]
        self.assertEqual(shares, sorted(shares, reverse=True))

    def test_growth_trend_is_positive(self):
        growth = {row["service"]: row for row in analyzer.service_growth(self.records)}
        # Planted ~0.4%/day growth means second-half averages exceed first-half.
        for row in growth.values():
            self.assertGreater(row["growth_pct"], 0.0)


class AnomalyTests(unittest.TestCase):
    def test_sample_spike_days_are_flagged(self):
        records = analyzer.load_records(SAMPLE)
        anomalies = analyzer.detect_anomalies(records)
        flagged = {a.day for a in anomalies}
        self.assertIn(date(2026, 11, 15), flagged)
        self.assertIn(date(2026, 11, 16), flagged)
        spike = next(a for a in anomalies if a.day == date(2026, 11, 15))
        self.assertGreater(spike.day_over_day_pct, 50.0)
        self.assertGreater(spike.z_score, 3.0)

    def test_flat_series_has_no_anomalies(self):
        records = make_records([100.0] * 30)
        self.assertEqual(analyzer.detect_anomalies(records), [])

    def test_day_over_day_threshold_is_configurable(self):
        records = make_records([100.0] * 20 + [160.0])
        self.assertEqual(len(analyzer.detect_anomalies(records, threshold_pct=50.0)), 1)
        # A very high threshold on both detectors suppresses the flag.
        self.assertEqual(
            analyzer.detect_anomalies(records, threshold_pct=500.0, zscore_threshold=999.0),
            [],
        )

    def test_drop_back_to_normal_is_not_an_anomaly(self):
        records = make_records([100.0] * 20 + [300.0, 100.0, 100.0])
        flagged = [a.day for a in analyzer.detect_anomalies(records)]
        self.assertEqual(len(flagged), 1)


class ForecastAndHintsTests(unittest.TestCase):
    def test_forecast_is_avg_daily_times_days(self):
        records = make_records([100.0] * 20)
        result = analyzer.forecast(records, days=30)
        self.assertEqual(result["avg_daily_usd"], 100.0)
        self.assertEqual(result["forecast_total_usd"], 3000.0)

    def test_forecast_excludes_anomaly_days(self):
        records = make_records([100.0] * 13 + [500.0])
        spike_day = records[-1].day
        result = analyzer.forecast(records, days=10, exclude_dates={spike_day})
        self.assertEqual(result["avg_daily_usd"], 100.0)
        self.assertEqual(result["excluded_anomaly_days"], 1)

    def test_forecast_rejects_non_positive_days(self):
        with self.assertRaises(ValueError):
            analyzer.forecast(make_records([100.0]), days=0)

    def test_savings_hints_reference_findings(self):
        records = analyzer.load_records(SAMPLE)
        hints = analyzer.savings_hints(records, analyzer.detect_anomalies(records))
        joined = " ".join(hints).lower()
        self.assertIn("non-production", joined)
        self.assertIn("2026-11-15", joined)
        self.assertIn("compute", joined)

    def test_chart_has_one_line_per_day(self):
        records = analyzer.load_records(SAMPLE)
        chart = analyzer.render_daily_chart(records)
        self.assertEqual(len(chart.splitlines()), 60)
        self.assertIn("2026-11-15", chart)


class SummarizeTests(unittest.TestCase):
    def test_summary_structure(self):
        summary = analyzer.summarize(analyzer.load_records(SAMPLE))
        self.assertEqual(summary["date_range"]["days"], 60)
        self.assertGreater(summary["total_usd"], 0)
        self.assertEqual(len(summary["daily_totals"]), 60)
        self.assertTrue(summary["anomalies"])
        self.assertIn("forecast_total_usd", summary["forecast"])


if __name__ == "__main__":
    unittest.main()
