"""Command-line interface for the cloud cost monitor.

Exit codes:
    0  analysis ran, no anomaly above the configured threshold
       (or --no-fail-on-anomaly was given)
    1  analysis ran and at least one anomaly is above threshold
    2  usage / input error (missing file, invalid CSV, bad arguments)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import analyzer

DEFAULT_CSV = Path(__file__).resolve().parent.parent / "data" / "sample_billing.csv"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cloud-cost-monitor",
        description=(
            "Analyze a cloud billing-style CSV: totals, breakdowns, daily "
            "trend, spike/anomaly detection, top drivers, and a simple "
            "forecast. Bundled sample data is fictional/simulated."
        ),
    )
    parser.add_argument(
        "csv_path",
        nargs="?",
        default=str(DEFAULT_CSV),
        help="billing CSV to analyze (default: bundled simulated sample)",
    )
    parser.add_argument(
        "--threshold-pct",
        type=float,
        default=50.0,
        help="day-over-day %% jump that counts as an anomaly (default: 50)",
    )
    parser.add_argument(
        "--zscore-threshold",
        type=float,
        default=3.0,
        help="z-score vs 14-day rolling baseline that counts as an anomaly (default: 3.0)",
    )
    parser.add_argument(
        "--forecast-days",
        type=int,
        default=30,
        help="days to forecast from the recent average daily cost (default: 30)",
    )
    parser.add_argument(
        "--no-chart",
        action="store_true",
        help="omit the daily text bar chart from text output",
    )
    parser.add_argument(
        "--no-fail-on-anomaly",
        action="store_true",
        help="exit 0 even when anomalies are found (default: exit 1)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit the full summary as JSON instead of text",
    )
    return parser


def _money(value: float) -> str:
    return f"${value:,.2f}"


def render_text(summary: dict, records, show_chart: bool = True) -> str:
    lines: list[str] = []
    rng = summary["date_range"]
    lines.append("Cloud Cost Monitor (simulated/sample billing data)")
    lines.append("=" * 52)
    lines.append(
        f"Period: {rng['start']} to {rng['end']} ({rng['days']} days, "
        f"{summary['record_count']} records)"
    )
    lines.append(f"Total cost: {_money(summary['total_usd'])}")
    lines.append(f"Average daily cost: {_money(summary['avg_daily_usd'])}")
    lines.append("")
    lines.append("Cost by month:")
    for month, cost in summary["cost_by_month_usd"].items():
        lines.append(f"  {month}  {_money(cost)}")
    lines.append("")
    lines.append("Cost by service:")
    for row in summary["cost_by_service"]:
        lines.append(f"  {row['name']:<12} {_money(row['cost_usd']):>12}  {row['share_pct']:5.1f}%")
    lines.append("")
    lines.append("Cost by environment:")
    for row in summary["cost_by_environment"]:
        lines.append(f"  {row['name']:<12} {_money(row['cost_usd']):>12}  {row['share_pct']:5.1f}%")
    lines.append("")
    lines.append("Top cost drivers (service + environment):")
    for row in summary["top_cost_drivers"]:
        lines.append(
            f"  {row['service']:<12} {row['environment']:<12} "
            f"{_money(row['cost_usd']):>12}  {row['share_pct']:5.1f}%"
        )
    if show_chart:
        lines.append("")
        lines.append("Daily trend:")
        lines.append(analyzer.render_daily_chart(records))
    lines.append("")
    if summary["anomalies"]:
        lines.append(f"Anomalies detected: {len(summary['anomalies'])}")
        for anomaly in summary["anomalies"]:
            lines.append(
                f"  {anomaly['date']}  total {_money(anomaly['total_usd'])}"
                + (
                    f"  ({anomaly['day_over_day_pct']:+.1f}% day-over-day)"
                    if anomaly["day_over_day_pct"] is not None
                    else ""
                )
            )
            for reason in anomaly["reasons"]:
                lines.append(f"      - {reason}")
    else:
        lines.append("Anomalies detected: none above threshold")
    lines.append("")
    fc = summary["forecast"]
    excluded_note = (
        f", excluding {fc['excluded_anomaly_days']} anomaly day(s)"
        if fc.get("excluded_anomaly_days")
        else ""
    )
    lines.append(
        f"Forecast: {_money(fc['forecast_total_usd'])} for the next "
        f"{fc['forecast_days']} days "
        f"(avg {_money(fc['avg_daily_usd'])}/day over the last "
        f"{fc['window_days']} non-anomaly days{excluded_note})"
    )
    lines.append("")
    lines.append("Savings hints (generic, based on the findings above):")
    for hint in summary["savings_hints"]:
        lines.append(f"  - {hint}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.threshold_pct < 0 or args.zscore_threshold < 0 or args.forecast_days <= 0:
        print("error: thresholds must be >= 0 and --forecast-days must be positive",
              file=sys.stderr)
        return 2
    try:
        records = analyzer.load_records(args.csv_path)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    summary = analyzer.summarize(
        records,
        threshold_pct=args.threshold_pct,
        zscore_threshold=args.zscore_threshold,
        forecast_days=args.forecast_days,
    )
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(render_text(summary, records, show_chart=not args.no_chart))
    if summary["anomalies"] and not args.no_fail_on_anomaly:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
