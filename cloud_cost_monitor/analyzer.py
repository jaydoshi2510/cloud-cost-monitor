"""Core analysis logic for the cloud cost monitor.

Stdlib only. Input is a billing-style CSV with columns:
    date,service,environment,tag,cost_usd

The bundled sample data is fictional/simulated (see data/sample_billing.csv
and scripts/generate_sample_data.py). Nothing here talks to a real cloud
provider or a real billing account.
"""

from __future__ import annotations

import csv
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REQUIRED_COLUMNS = {"date", "service", "environment", "cost_usd"}


@dataclass(frozen=True)
class BillingRecord:
    day: date
    service: str
    environment: str
    tag: str
    cost_usd: float


@dataclass(frozen=True)
class Anomaly:
    day: date
    total_usd: float
    previous_day_usd: float | None
    day_over_day_pct: float | None
    baseline_mean_usd: float | None
    baseline_stdev_usd: float | None
    z_score: float | None
    reasons: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "date": self.day.isoformat(),
            "total_usd": round(self.total_usd, 2),
            "previous_day_usd": _round_or_none(self.previous_day_usd),
            "day_over_day_pct": _round_or_none(self.day_over_day_pct),
            "baseline_mean_usd": _round_or_none(self.baseline_mean_usd),
            "baseline_stdev_usd": _round_or_none(self.baseline_stdev_usd),
            "z_score": _round_or_none(self.z_score),
            "reasons": list(self.reasons),
        }


def _round_or_none(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def load_records(path: str | Path) -> list[BillingRecord]:
    """Load and validate billing records from a CSV file.

    Lines starting with '#' are treated as comments, which lets the sample
    file carry a 'simulated data' banner.
    """
    records: list[BillingRecord] = []
    with open(path, newline="", encoding="utf-8") as handle:
        rows = [line for line in handle if not line.lstrip().startswith("#")]
    if not rows:
        raise ValueError(f"No data found in {path}")
    reader = csv.DictReader(rows)
    if reader.fieldnames is None:
        raise ValueError(f"Missing CSV header in {path}")
    missing = REQUIRED_COLUMNS - {name.strip() for name in reader.fieldnames}
    if missing:
        raise ValueError(f"CSV is missing required column(s): {', '.join(sorted(missing))}")
    for line_number, row in enumerate(reader, start=2):
        try:
            records.append(
                BillingRecord(
                    day=date.fromisoformat(row["date"].strip()),
                    service=row["service"].strip().lower(),
                    environment=row["environment"].strip().lower(),
                    tag=(row.get("tag") or "").strip().lower(),
                    cost_usd=float(row["cost_usd"]),
                )
            )
        except (ValueError, AttributeError) as exc:
            raise ValueError(f"Invalid row {line_number} in {path}: {row!r}") from exc
    if not records:
        raise ValueError(f"No billing records found in {path}")
    records.sort(key=lambda r: (r.day, r.service, r.environment))
    return records


def total_cost(records: list[BillingRecord]) -> float:
    return sum(r.cost_usd for r in records)


def cost_by_month(records: list[BillingRecord]) -> dict[str, float]:
    totals: dict[str, float] = defaultdict(float)
    for r in records:
        totals[r.day.strftime("%Y-%m")] += r.cost_usd
    return dict(sorted(totals.items()))


def _shares(totals: dict[str, float]) -> list[dict]:
    grand = sum(totals.values())
    return [
        {
            "name": name,
            "cost_usd": round(cost, 2),
            "share_pct": round(100.0 * cost / grand, 2) if grand else 0.0,
        }
        for name, cost in sorted(totals.items(), key=lambda item: item[1], reverse=True)
    ]


def cost_by_service(records: list[BillingRecord]) -> list[dict]:
    totals: dict[str, float] = defaultdict(float)
    for r in records:
        totals[r.service] += r.cost_usd
    return _shares(dict(totals))


def cost_by_environment(records: list[BillingRecord]) -> list[dict]:
    totals: dict[str, float] = defaultdict(float)
    for r in records:
        totals[r.environment] += r.cost_usd
    return _shares(dict(totals))


def daily_totals(records: list[BillingRecord]) -> list[tuple[date, float]]:
    totals: dict[date, float] = defaultdict(float)
    for r in records:
        totals[r.day] += r.cost_usd
    return sorted(totals.items())


def detect_anomalies(
    records: list[BillingRecord],
    threshold_pct: float = 50.0,
    zscore_threshold: float = 3.0,
    baseline_days: int = 14,
) -> list[Anomaly]:
    """Flag days that spike versus the previous day and/or a rolling baseline.

    A day is an anomaly when either:
    - its total jumps by at least ``threshold_pct`` percent day-over-day, or
    - its z-score against the previous ``baseline_days`` daily totals is at
      least ``zscore_threshold`` (needs at least 3 baseline days and a
      non-zero standard deviation).
    Only upward spikes are flagged; drops back to normal are not anomalies.
    Days already flagged as anomalies are excluded from later baselines, so
    a multi-day spike does not inflate the baseline and mask its own tail.
    """
    daily = daily_totals(records)
    anomalies: list[Anomaly] = []
    anomaly_indexes: set[int] = set()
    for index, (day, total) in enumerate(daily):
        reasons: list[str] = []
        previous = daily[index - 1][1] if index > 0 else None
        dod_pct = None
        if previous:
            dod_pct = 100.0 * (total - previous) / previous
            if dod_pct >= threshold_pct:
                reasons.append(
                    f"day-over-day jump of {dod_pct:.1f}% (threshold {threshold_pct:.1f}%)"
                )
        baseline = [
            value
            for i, (_, value) in enumerate(daily[max(0, index - baseline_days):index],
                                             start=max(0, index - baseline_days))
            if i not in anomaly_indexes
        ]
        mean = stdev = z_score = None
        if len(baseline) >= 3:
            mean = statistics.fmean(baseline)
            stdev = statistics.pstdev(baseline)
            if stdev > 0:
                z_score = (total - mean) / stdev
                if z_score >= zscore_threshold:
                    reasons.append(
                        f"z-score {z_score:.2f} vs {len(baseline)}-day rolling "
                        f"baseline (threshold {zscore_threshold:.2f})"
                    )
        if reasons:
            anomaly_indexes.add(index)
            anomalies.append(
                Anomaly(day, total, previous, dod_pct, mean, stdev, z_score, tuple(reasons))
            )
    return anomalies


def top_cost_drivers(records: list[BillingRecord], limit: int = 5) -> list[dict]:
    """Largest service + environment combinations, with share of total."""
    totals: dict[tuple[str, str], float] = defaultdict(float)
    for r in records:
        totals[(r.service, r.environment)] += r.cost_usd
    grand = sum(totals.values())
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)[:limit]
    return [
        {
            "service": service,
            "environment": environment,
            "cost_usd": round(cost, 2),
            "share_pct": round(100.0 * cost / grand, 2) if grand else 0.0,
        }
        for (service, environment), cost in ranked
    ]


def forecast(
    records: list[BillingRecord],
    days: int = 30,
    window_days: int = 14,
    exclude_dates: set[date] | None = None,
) -> dict:
    """Simple forecast: mean daily cost over the recent window x days.

    Deliberately simple and transparent: the plain mean of the last
    ``window_days`` daily totals, excluding any anomaly spike days passed
    in ``exclude_dates`` so a one-off spike does not inflate the run-rate.
    Treat it as a rough run-rate, not a prediction.
    """
    if days <= 0:
        raise ValueError("forecast days must be positive")
    daily = daily_totals(records)
    window = daily[-window_days:] if window_days > 0 else daily
    excluded = exclude_dates or set()
    usable = [(day, value) for day, value in window if day not in excluded] or window
    avg_daily = statistics.fmean(value for _, value in usable)
    return {
        "window_days": len(usable),
        "excluded_anomaly_days": len(window) - len(usable),
        "avg_daily_usd": round(avg_daily, 2),
        "forecast_days": days,
        "forecast_total_usd": round(avg_daily * days, 2),
    }


def service_growth(records: list[BillingRecord]) -> list[dict]:
    """Compare each service's mean daily cost, first half vs second half."""
    daily_by_service: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    all_days = sorted({r.day for r in records})
    for r in records:
        daily_by_service[r.service][r.day] += r.cost_usd
    midpoint = len(all_days) // 2
    first, second = all_days[:midpoint], all_days[midpoint:]
    results = []
    for service, per_day in daily_by_service.items():
        first_avg = statistics.fmean(per_day.get(d, 0.0) for d in first) if first else 0.0
        second_avg = statistics.fmean(per_day.get(d, 0.0) for d in second) if second else 0.0
        growth = 100.0 * (second_avg - first_avg) / first_avg if first_avg else 0.0
        results.append(
            {
                "service": service,
                "first_half_avg_daily_usd": round(first_avg, 2),
                "second_half_avg_daily_usd": round(second_avg, 2),
                "growth_pct": round(growth, 2),
            }
        )
    return sorted(results, key=lambda item: item["growth_pct"], reverse=True)


def savings_hints(records: list[BillingRecord], anomalies: list[Anomaly]) -> list[str]:
    """Generic, findings-based hints. Deliberately not provider-specific advice."""
    hints: list[str] = []
    by_env = {row["name"]: row for row in cost_by_environment(records)}
    non_prod_share = sum(
        row["share_pct"] for name, row in by_env.items() if name != "production"
    )
    if non_prod_share >= 20.0:
        hints.append(
            f"Non-production environments are {non_prod_share:.1f}% of spend; "
            "check for idle dev/staging resources and consider scheduled "
            "shutdowns outside working hours."
        )
    growth = service_growth(records)
    if growth and growth[0]["growth_pct"] >= 15.0:
        top = growth[0]
        hints.append(
            f"'{top['service']}' is the fastest-growing service "
            f"(+{top['growth_pct']:.1f}% mean daily cost, second half vs first); "
            "confirm the growth is expected usage, not a leak or runaway job."
        )
    if anomalies:
        days = ", ".join(a.day.isoformat() for a in anomalies)
        hints.append(
            f"Investigate the spike day(s) {days} first: check recent deploys, "
            "scaling events, and retries/jobs that may have run unchecked."
        )
    drivers = top_cost_drivers(records, limit=1)
    if drivers and drivers[0]["share_pct"] >= 30.0:
        d = drivers[0]
        hints.append(
            f"{d['service']} in {d['environment']} alone is {d['share_pct']:.1f}% "
            "of total spend; rightsizing or commitment discounts there would "
            "have the largest effect (evaluate before committing)."
        )
    by_service = {row["name"]: row for row in cost_by_service(records)}
    network = by_service.get("network")
    if network and network["share_pct"] >= 10.0:
        hints.append(
            f"Network is {network['share_pct']:.1f}% of spend; review data-transfer "
            "paths and cross-region traffic for avoidable egress."
        )
    if not hints:
        hints.append("No obvious waste signals in this window; keep monitoring daily.")
    return hints


def render_daily_chart(records: list[BillingRecord], width: int = 40) -> str:
    """Text bar chart of daily totals, one line per day."""
    daily = daily_totals(records)
    peak = max(value for _, value in daily) if daily else 0.0
    lines = []
    for day, total in daily:
        bar_len = int(round(width * total / peak)) if peak else 0
        lines.append(f"{day.isoformat()} | {'#' * bar_len:<{width}} ${total:,.2f}")
    return "\n".join(lines)


def summarize(
    records: list[BillingRecord],
    threshold_pct: float = 50.0,
    zscore_threshold: float = 3.0,
    forecast_days: int = 30,
) -> dict:
    daily = daily_totals(records)
    anomalies = detect_anomalies(records, threshold_pct, zscore_threshold)
    return {
        "record_count": len(records),
        "date_range": {
            "start": daily[0][0].isoformat(),
            "end": daily[-1][0].isoformat(),
            "days": len(daily),
        },
        "total_usd": round(total_cost(records), 2),
        "avg_daily_usd": round(statistics.fmean(v for _, v in daily), 2),
        "cost_by_month_usd": {k: round(v, 2) for k, v in cost_by_month(records).items()},
        "cost_by_service": cost_by_service(records),
        "cost_by_environment": cost_by_environment(records),
        "daily_totals": [
            {"date": day.isoformat(), "total_usd": round(total, 2)} for day, total in daily
        ],
        "anomalies": [a.to_dict() for a in anomalies],
        "top_cost_drivers": top_cost_drivers(records),
        "service_growth": service_growth(records),
        "forecast": forecast(
            records, days=forecast_days, exclude_dates={a.day for a in anomalies}
        ),
        "savings_hints": savings_hints(records, anomalies),
    }
