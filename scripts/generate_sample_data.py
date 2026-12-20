#!/usr/bin/env python3
"""Generate the fictional/simulated sample billing CSV deterministically.

No randomness and no real account data: every value comes from the fixed
formulas below, so re-running this script always reproduces
data/sample_billing.csv byte for byte.

Shape of the data (60 days, 2026-10-01 to 2026-11-29):
- 5 services x 3 environments, one row per day/service/environment.
- Gradual growth of ~0.4%/day across the board.
- Weekends dip for development/staging (nobody deploys on Saturday).
- A clear cost spike: production compute is multiplied by 3.2x on
  2026-11-15 and 2.6x on 2026-11-16, then returns to normal -- the kind
  of runaway-job / mis-scaled-service event the anomaly detector should
  catch.
"""

from __future__ import annotations

import csv
import math
from datetime import date, timedelta
from pathlib import Path

START = date(2026, 10, 1)
DAYS = 60
GROWTH_PER_DAY = 0.004

# Base daily cost in USD per (service, environment).
BASE_COSTS = {
    ("compute", "production"): 42.00,
    ("compute", "staging"): 12.00,
    ("compute", "development"): 8.00,
    ("storage", "production"): 9.00,
    ("storage", "staging"): 3.00,
    ("storage", "development"): 2.00,
    ("database", "production"): 18.00,
    ("database", "staging"): 5.00,
    ("database", "development"): 3.00,
    ("network", "production"): 7.00,
    ("network", "staging"): 2.00,
    ("network", "development"): 1.00,
    ("monitoring", "production"): 4.00,
    ("monitoring", "staging"): 1.00,
    ("monitoring", "development"): 1.00,
}

TAGS = {
    "production": "team=platform",
    "staging": "team=platform",
    "development": "team=engineering",
}

# (date, service, environment) -> multiplier for the planted spike.
SPIKES = {
    (date(2026, 11, 15), "compute", "production"): 3.2,
    (date(2026, 11, 16), "compute", "production"): 2.6,
}


def daily_cost(day_index: int, day: date, service: str, environment: str) -> float:
    base = BASE_COSTS[(service, environment)]
    growth = (1.0 + GROWTH_PER_DAY) ** day_index
    # Small deterministic wobble so the series is not a perfect straight line.
    wobble = 1.0 + 0.03 * math.sin(day_index * 1.7 + len(service))
    weekend_factor = 1.0
    if day.weekday() >= 5 and environment != "production":
        weekend_factor = 0.55
    cost = base * growth * wobble * weekend_factor
    cost *= SPIKES.get((day, service, environment), 1.0)
    return round(cost, 2)


def main() -> None:
    out_path = Path(__file__).resolve().parent.parent / "data" / "sample_billing.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as handle:
        handle.write("# SIMULATED / FICTIONAL billing data for a portfolio project.\n")
        handle.write("# Generated deterministically by scripts/generate_sample_data.py\n")
        handle.write("# Not from any real cloud account. Contains a planted cost\n")
        handle.write("# spike in production compute on 2026-11-15/16.\n")
        writer = csv.writer(handle)
        writer.writerow(["date", "service", "environment", "tag", "cost_usd"])
        for day_index in range(DAYS):
            day = START + timedelta(days=day_index)
            for (service, environment) in sorted(BASE_COSTS):
                writer.writerow(
                    [
                        day.isoformat(),
                        service,
                        environment,
                        TAGS[environment],
                        f"{daily_cost(day_index, day, service, environment):.2f}",
                    ]
                )
    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
