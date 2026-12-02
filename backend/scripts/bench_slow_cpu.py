"""Does the optimized solver find a plan on a slow CPU? (Render's free plan gives 0.1 CPU.)

Loads a city's real places from the database, gives them group-style scores in 0..1, and
runs CP-SAT on a multi-day trip with straight-line travel (no network). Prints the status,
stop count, and time, plus the greedy baseline.

    docker run --rm --cpus 0.1 --network zoba_default --env-file .env -e CPSAT_WORKERS=1 \
        -v "$PWD/backend:/src" -w /src zoba-backend python scripts/bench_slow_cpu.py
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from app.core.database import engine  # noqa: E402
from app.services.scheduler import (  # noqa: E402
    Candidate,
    OpeningWindow,
    schedule_trip,
    straight_line_estimator,
    visit_minutes,
)
from app.services.scheduler_cpsat import solve_trip  # noqa: E402

SQL = text(
    """
    SELECT d.destination_id, d.name, d.category, d.est_duration_min,
           ST_Y(d.geom::geometry) AS lat, ST_X(d.geom::geometry) AS lon,
           COALESCE(h.windows, '[]'::json) AS windows
    FROM destination d
    LEFT JOIN (
        SELECT destination_id,
               json_agg(json_build_object('weekday', weekday, 'open_min', open_min, 'close_min', close_min)) AS windows
        FROM destination_hours GROUP BY destination_id
    ) h ON h.destination_id = d.destination_id
    WHERE d.city_id = :city
    """
)


async def load(city: str) -> list[Candidate]:
    async with engine.connect() as c:
        rows = (await c.execute(SQL, {"city": city})).mappings().all()
    rng = random.Random(7)
    out = []
    for r in rows:
        raw = r["windows"] if not isinstance(r["windows"], str) else json.loads(r["windows"])
        out.append(
            Candidate(
                destination_id=r["destination_id"],
                name=r["name"],
                score=round(rng.random(), 3),
                location=(float(r["lat"]), float(r["lon"])),
                duration_min=visit_minutes(r["est_duration_min"], r["category"]),
                windows=tuple(OpeningWindow(w["weekday"], w["open_min"], w["close_min"]) for w in raw),
            )
        )
    return out


def main() -> None:
    city = os.environ.get("CITY", "chicago")
    n_days = int(os.environ.get("DAYS", "4"))
    candidates = asyncio.run(load(city))
    top = int(os.environ.get("TOP", "0"))
    if top:
        candidates = sorted(candidates, key=lambda c: -c.score)[:top]
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(n_days)]
    kwargs = dict(days=days, day_start_minute=9 * 60, day_end_minute=21 * 60,
                  home_base=(41.89, -87.64), travel=straight_line_estimator())
    t = time.perf_counter()
    greedy = schedule_trip(candidates, **kwargs)
    print(f"greedy: {len(greedy.stops)} stops, score {greedy.total_score:.2f}, {time.perf_counter() - t:.2f}s")
    t = time.perf_counter()
    result = solve_trip(candidates, **kwargs)
    print(
        f"cpsat:  status={result.status}, {len(result.itinerary.stops)} stops, "
        f"score {result.itinerary.total_score:.2f}, solver {result.wall_time_s:.1f}s, total {time.perf_counter() - t:.1f}s"
    )


if __name__ == "__main__":
    main()
