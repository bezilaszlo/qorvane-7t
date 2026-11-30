"""Seed synthetic sensor readings into Postgres via COPY."""

import argparse
import asyncio
import math
import os
import random
import time
from datetime import UTC, datetime

import asyncpg

PROFILES: dict[str, tuple[float, float, float]] = {
    "temperature": (15.0, 8.0, 0.6),
    "humidity": (60.0, 20.0, 2.0),
    "wind_speed": (6.0, 3.0, 1.2),
    "pressure": (1013.0, 6.0, 0.8),
}
LOWER_BOUNDS = {"humidity": 0.0, "wind_speed": 0.0}
UPPER_BOUNDS = {"humidity": 100.0}
CREATE_STAGE = "CREATE TEMP TABLE IF NOT EXISTS stage (LIKE readings) ON COMMIT DELETE ROWS"
MERGE = "INSERT INTO readings SELECT * FROM stage ON CONFLICT (sensor_id, metric, ts) DO NOTHING"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sensors", type=int, default=10)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--metrics", default="temperature,humidity,wind_speed")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--end", type=datetime.fromisoformat, default=None, help="ISO 8601, default now"
    )
    parser.add_argument("--truncate", action="store_true", help="TRUNCATE readings first")
    return parser.parse_args()


def dsn() -> str:
    url = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/sensors")
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def build_timestamps(end: datetime, days: int, interval: int) -> list[datetime]:
    """Oldest first, aligned to the interval, the last one at or before `end`."""
    last = int(end.timestamp()) // interval * interval
    count = days * 86400 // interval
    first = last - (count - 1) * interval
    return [datetime.fromtimestamp(first + i * interval, UTC) for i in range(count)]


def metric_values(
    metric: str, stamps: list[datetime], rng: random.Random, sensor_offset: float
) -> list[float]:
    mean, amp, noise = PROFILES.get(metric, (10.0, 5.0, 0.5))
    lo = LOWER_BOUNDS.get(metric, -math.inf)
    hi = UPPER_BOUNDS.get(metric, math.inf)
    phase = rng.uniform(0, 2 * math.pi)
    base = mean + sensor_offset * amp * 0.3
    values = []
    for ts in stamps:
        # One sine cycle per day, plus noise, clamped to the metric's physical bounds.
        day_fraction = (ts.hour * 3600 + ts.minute * 60 + ts.second) / 86400
        value = base + amp * math.sin(2 * math.pi * day_fraction + phase) + rng.gauss(0, noise)
        values.append(round(min(max(value, lo), hi), 3))
    return values


async def main() -> None:
    args = parse_args()
    metrics = [m.strip() for m in args.metrics.split(",") if m.strip()]
    end = (args.end or datetime.now(UTC)).astimezone(UTC)
    stamps = build_timestamps(end, args.days, args.interval_seconds)
    rng = random.Random(args.seed)  # noqa: S311
    digits = max(3, len(str(args.sensors)))  # sensor-001 .. sensor-010, so ids sort
    conn = await asyncpg.connect(dsn())
    if args.truncate:
        await conn.execute("TRUNCATE readings")
    started = time.perf_counter()
    written = inserted = 0
    for number in range(1, args.sensors + 1):
        sensor_id = f"sensor-{number:0{digits}d}"
        offset = rng.uniform(-1, 1)
        records = []
        for metric in metrics:
            values = metric_values(metric, stamps, rng, offset)
            for ts, value in zip(stamps, values, strict=True):
                records.append((sensor_id, metric, ts, value))
        async with conn.transaction():
            await conn.execute(CREATE_STAGE)
            await conn.copy_records_to_table(
                "stage", records=records, columns=["sensor_id", "metric", "ts", "value"]
            )
            status = await conn.execute(MERGE)
        written += len(records)
        # asyncpg returns the command tag, "INSERT 0 <rows inserted>".
        inserted += int(status.split()[-1])
        elapsed = time.perf_counter() - started
        print(f"{sensor_id}: {written:,} rows copied, {inserted:,} new, {elapsed:.1f}s", flush=True)
    await conn.execute("ANALYZE readings")
    await conn.close()
    elapsed = time.perf_counter() - started
    print(
        f"done: {written:,} rows copied ({inserted:,} new, {written - inserted:,} duplicates) "
        f"in {elapsed:.1f}s = {written / elapsed:,.0f} rows/s; "
        f"range {stamps[0].isoformat()} .. {stamps[-1].isoformat()}"
    )


if __name__ == "__main__":
    asyncio.run(main())
