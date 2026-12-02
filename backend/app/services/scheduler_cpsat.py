"""Constraint-programming itinerary solver, built on OR-Tools CP-SAT.

This is the second of the two solvers promised in the project proposal. The
greedy heuristic in ``scheduler.py`` always returns something feasible fast;
this one searches far more of the space and reports how good its answer is,
but can time out. Both expose the same signature and return the same
``Itinerary``, so ``solver_comparison.py`` can run them head to head on
identical input.

MODEL
-----
The problem is a Team Orienteering Problem with Time Windows: choose a subset
of destinations and sequence them across D days, maximising collected score,
subject to opening hours, travel time between consecutive stops, and a daily
time budget.

Each day is modelled as a circuit over (home base + every candidate). A
node that is "self-looped" is simply not visited that day, which is the
standard CP-SAT trick for optional nodes. Arc literals carry the time
propagation: if the tour goes i -> j, then j cannot start until i has
finished and the traveller has crossed the distance.

A destination may be visited at most once across the whole trip, so the
per-day visit booleans for one destination sum to at most one.

FAIRNESS
--------
Fairness is not a constraint here. It enters upstream: the scores handed to
the solver are already the regret-bounded group utility computed in
``api/itinerary.py``. Keeping the objective identical to the greedy
solver's is what makes the comparison between them meaningful — the two
solvers optimise the same thing, so any difference is search quality, not a
different goal.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from app.services.scheduler import (
    Candidate,
    Coordinate,
    Itinerary,
    LockedStop,
    ScheduledStop,
    TravelEstimator,
    schedule_trip,
)

SCORE_SCALE = 1000
"""CP-SAT is integral; scores are floats. Scale, round, and divide back out."""

logger = logging.getLogger(__name__)

DEFAULT_TIME_LIMIT_SECONDS = 10.0

DEFAULT_WORKERS = max(1, int(os.environ.get("CPSAT_WORKERS", "8")))
"""Parallel search workers. Each one keeps its own copy of the model, so memory
grows with this (8 workers add ~250 MB on a week-long trip). Set CPSAT_WORKERS=1
or 2 on small hosts, e.g. a 512 MB free tier."""

DEFAULT_PRESOLVE = os.environ.get("CPSAT_PRESOLVE", "true").lower() not in ("0", "false", "no", "off")
"""CP-SAT simplifies the model before searching. On a fast CPU that pays off; on a
slow one (0.1 vCPU free hosts) it can use the whole time limit, so the search never
starts. Measured at 0.1 CPU, 4-day Chicago trip: presolve on found nothing, off
returned a plan 5-6% better than greedy. Set CPSAT_PRESOLVE=false on such hosts."""

DEFAULT_MAX_CANDIDATES = max(0, int(os.environ.get("CPSAT_MAX_CANDIDATES", "0")))
"""Give CP-SAT only the best-scored N places (0 = all). The model has a route choice
between every pair of places on every day, so it grows with N squared; ~30 is plenty
for a week and lets a slow CPU prove optimality. Places left out stay "unscheduled"."""


class SolverUnavailable(RuntimeError):
    """Raised when OR-Tools is not installed in this environment."""


@dataclass(frozen=True)
class CpSatResult:
    """An itinerary plus what the solver itself reported about the search."""

    itinerary: Itinerary
    status: str
    objective: float
    best_bound: float
    wall_time_s: float

    @property
    def is_optimal(self) -> bool:
        return self.status == "OPTIMAL"

    @property
    def optimality_gap(self) -> float:
        """How far the answer could still be from the true optimum, as a fraction.

        Zero means proved optimal. This is the number that justifies the
        solver existing: the greedy heuristic cannot tell you how good its
        answer is, and this one can.
        """
        if self.objective <= 0:
            return 0.0 if self.best_bound <= 0 else 1.0
        return max(0.0, (self.best_bound - self.objective) / self.objective)


GREEDY_FALLBACK = "GREEDY_FALLBACK"
"""Status reported when CP-SAT found nothing in time and the greedy plan was used."""


def _with_unscheduled(itinerary: Itinerary, pool: Sequence[Candidate]) -> Itinerary:
    """The same plan, listing every candidate it doesn't visit (including ones trimmed by the cap)."""
    visited = {stop.destination_id for stop in itinerary.stops}
    return Itinerary(
        stops=itinerary.stops,
        unscheduled=tuple(c.destination_id for c in pool if c.destination_id not in visited),
        total_score=itinerary.total_score,
    )


def _add_complete_hint(
    model,
    *,
    seed: Itinerary,
    pool: Sequence[Candidate],
    n_days: int,
    day_start_minute: int,
    visit,
    start,
    depot_vars,
    first_vars,
    last_vars,
    arc_vars,
    pick_vars,
    before_vars,
) -> None:
    """Hint every decision variable from the greedy plan."""
    index_of = {c.destination_id: i for i, c in enumerate(pool)}
    order: dict[int, list[tuple[int, int]]] = {d: [] for d in range(n_days)}  # day -> [(start, i)]
    for stop in seed.stops:
        i = index_of.get(stop.destination_id)
        if stop.locked or i is None or not 0 <= stop.day_index < n_days:
            continue
        order[stop.day_index].append((stop.start_minute, i))

    starts: dict[tuple[int, int], int] = {}
    for d in range(n_days):
        sequence = [i for _, i in sorted(order[d])]
        starts.update({(d, i): minute for minute, i in order[d]})
        visited = set(sequence)
        model.AddHint(depot_vars[d], 0 if sequence else 1)
        for i in range(len(pool)):
            model.AddHint(visit[d][i], 1 if i in visited else 0)
            model.AddHint(first_vars[(d, i)], 1 if sequence and sequence[0] == i else 0)
            model.AddHint(last_vars[(d, i)], 1 if sequence and sequence[-1] == i else 0)
        consecutive = set(zip(sequence, sequence[1:]))
        for (day, i, j), arc in arc_vars.items():
            if day == d:
                model.AddHint(arc, 1 if (i, j) in consecutive else 0)
        for i in range(len(pool)):
            minute = starts.get((d, i))
            chosen_window = False
            for pick, low, high in pick_vars.get((d, i), []):
                fits = (
                    minute is not None
                    and not chosen_window
                    and low <= minute
                    and minute + pool[i].duration_min <= high
                )
                model.AddHint(pick, 1 if fits else 0)
                chosen_window = chosen_window or fits
            if minute is not None:
                model.AddHint(start[d][i], minute)

    # Unvisited places still carry a start variable; on days with a pinned stop
    # it must sit on one side of it, so hint a side and a start that satisfy that.
    for day, i, before, busy_from, busy_to in before_vars:
        minute = starts.get((day, i))
        duration = pool[i].duration_min
        if minute is not None:
            model.AddHint(before, 1 if minute + duration <= busy_from else 0)
        elif day_start_minute + duration <= busy_from:
            model.AddHint(before, 1)
            model.AddHint(start[day][i], day_start_minute)
        else:
            model.AddHint(before, 0)
            model.AddHint(start[day][i], busy_to)


def _require_ortools():
    try:
        from ortools.sat.python import cp_model
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise SolverUnavailable(
            "OR-Tools is not installed. Add 'ortools' to backend/requirements.txt "
            "and reinstall, or use solver='greedy'."
        ) from exc
    return cp_model


def _travel_matrix(
    home: Coordinate, candidates: Sequence[Candidate], travel: TravelEstimator
) -> list[list[int]]:
    """Minutes between every pair. Index 0 is home base, 1..n are candidates."""
    points: list[Coordinate] = [home] + [c.location for c in candidates]
    size = len(points)
    matrix = [[0] * size for _ in range(size)]
    for i in range(size):
        for j in range(size):
            if i != j:
                matrix[i][j] = travel(points[i], points[j])
    return matrix


def solve_trip(
    candidates: Iterable[Candidate],
    *,
    days: Sequence[date],
    day_start_minute: int,
    day_end_minute: int,
    home_base: Coordinate,
    travel: TravelEstimator,
    locked: Iterable[LockedStop] = (),
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS,
    workers: int = DEFAULT_WORKERS,
    warm_start: bool = True,
    presolve: bool = DEFAULT_PRESOLVE,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
) -> CpSatResult:
    """Build an itinerary with CP-SAT. Same inputs as ``schedule_trip``."""
    cp_model = _require_ortools()

    if day_end_minute <= day_start_minute:
        raise ValueError("day_end_minute must be after day_start_minute")

    estimator = travel
    locked_stops = list(locked)
    pinned = {stop.destination_id for stop in locked_stops}

    pool = [c for c in candidates if c.destination_id not in pinned]
    pool.sort(key=lambda c: (-c.score, c.name, str(c.destination_id)))
    all_pool = pool
    if max_candidates:
        pool = pool[:max_candidates]

    if not pool and not locked_stops:
        return CpSatResult(Itinerary(), "OPTIMAL", 0.0, 0.0, 0.0)

    n = len(pool)
    n_days = len(days)
    matrix = _travel_matrix(home_base, pool, estimator)

    model = cp_model.CpModel()

    # Handles on every decision variable, so the greedy plan can be given to the
    # solver as a COMPLETE hint (see "WARM START" below).
    depot_vars: dict[int, object] = {}
    first_vars: dict[tuple[int, int], object] = {}
    last_vars: dict[tuple[int, int], object] = {}
    arc_vars: dict[tuple[int, int, int], object] = {}
    pick_vars: dict[tuple[int, int], list[tuple[object, int, int]]] = {}
    before_vars: list[tuple[int, int, object, int, int]] = []

    # visit[d][i] - candidate i is visited on day d
    visit = [[model.NewBoolVar(f"v_{d}_{i}") for i in range(n)] for d in range(n_days)]
    # start[d][i] - start minute (local midnight) on that day
    start = [
        [model.NewIntVar(day_start_minute, day_end_minute, f"s_{d}_{i}") for i in range(n)]
        for d in range(n_days)
    ]

    for d, day in enumerate(days):
        weekday = day.weekday()
        arcs = []
        # Depot self-loop lets a day be empty.
        depot_unused = model.NewBoolVar(f"depot_unused_{d}")
        depot_vars[d] = depot_unused
        arcs.append((0, 0, depot_unused))

        for i, candidate in enumerate(pool):
            node = i + 1
            arcs.append((node, node, visit[d][i].Not()))

            duration = candidate.duration_min
            windows = candidate.windows_on(weekday)

            if not candidate.windows:
                # Hours unknown: anywhere inside the day is allowed.
                model.Add(start[d][i] + duration <= day_end_minute).OnlyEnforceIf(visit[d][i])
            elif not windows:
                # Hours known and none today: the place is closed.
                model.Add(visit[d][i] == 0)
            else:
                picks = []
                for k, window in enumerate(windows):
                    low = max(day_start_minute, window.open_min)
                    high = min(day_end_minute, window.close_min)
                    if high - low < duration:
                        continue
                    pick = model.NewBoolVar(f"w_{d}_{i}_{k}")
                    model.Add(start[d][i] >= low).OnlyEnforceIf(pick)
                    model.Add(start[d][i] + duration <= high).OnlyEnforceIf(pick)
                    picks.append(pick)
                    pick_vars.setdefault((d, i), []).append((pick, low, high))
                if not picks:
                    model.Add(visit[d][i] == 0)
                else:
                    model.Add(sum(picks) == 1).OnlyEnforceIf(visit[d][i])
                    model.Add(sum(picks) == 0).OnlyEnforceIf(visit[d][i].Not())

            # Leaving home base for the first stop of the day.
            first = model.NewBoolVar(f"first_{d}_{i}")
            first_vars[(d, i)] = first
            arcs.append((0, node, first))
            model.Add(start[d][i] >= day_start_minute + matrix[0][node]).OnlyEnforceIf(first)
            model.AddImplication(first, visit[d][i])

            # Ending the day after this stop.
            last = model.NewBoolVar(f"last_{d}_{i}")
            last_vars[(d, i)] = last
            arcs.append((node, 0, last))
            model.AddImplication(last, visit[d][i])

        # Travel time between consecutive stops.
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                arc = model.NewBoolVar(f"a_{d}_{i}_{j}")
                arc_vars[(d, i, j)] = arc
                arcs.append((i + 1, j + 1, arc))
                model.Add(
                    start[d][j] >= start[d][i] + pool[i].duration_min + matrix[i + 1][j + 1]
                ).OnlyEnforceIf(arc)
                model.AddImplication(arc, visit[d][i])
                model.AddImplication(arc, visit[d][j])

        model.AddCircuit(arcs)

        # An empty day means nothing is visited that day.
        for i in range(n):
            model.AddImplication(depot_unused, visit[d][i].Not())

    # Each destination at most once across the whole trip.
    for i in range(n):
        model.Add(sum(visit[d][i] for d in range(n_days)) <= 1)

    # Pinned stops occupy their slot; nothing else may overlap them.
    for stop in locked_stops:
        if not 0 <= stop.day_index < n_days:
            continue
        busy_from = stop.start_minute
        busy_to = stop.start_minute + stop.duration_min
        for i, candidate in enumerate(pool):
            before = model.NewBoolVar(f"pre_{stop.day_index}_{i}")
            before_vars.append((stop.day_index, i, before, busy_from, busy_to))
            model.Add(start[stop.day_index][i] + candidate.duration_min <= busy_from).OnlyEnforceIf(before)
            model.Add(start[stop.day_index][i] >= busy_to).OnlyEnforceIf(before.Not())

    model.Maximize(
        sum(
            int(round(pool[i].score * SCORE_SCALE)) * visit[d][i]
            for d in range(n_days)
            for i in range(n)
        )
    )

    # WARM START
    # ----------
    # The greedy plan is always computed: it seeds the search and it is the
    # fallback when the search finds nothing in time.
    #
    # It is handed to CP-SAT as a COMPLETE hint: not only which places are
    # visited and when, but the route order (circuit arcs), first/last stops,
    # which opening window each visit uses, and the side of any pinned stop.
    # With a partial hint CP-SAT must search just to rebuild greedy's answer,
    # which on a slow CPU (0.1 vCPU on a free host) takes longer than the time
    # limit, so it returned nothing. A complete, feasible hint is accepted as
    # the first solution immediately, and the remaining time goes to improving it.
    seed = schedule_trip(
        pool,
        days=days,
        day_start_minute=day_start_minute,
        day_end_minute=day_end_minute,
        home_base=home_base,
        travel=estimator,
        locked=locked_stops,
    )
    # What plain greedy achieves on ALL candidates: the floor the optimizer must beat.
    baseline = seed if pool is all_pool else schedule_trip(
        all_pool,
        days=days,
        day_start_minute=day_start_minute,
        day_end_minute=day_end_minute,
        home_base=home_base,
        travel=estimator,
        locked=locked_stops,
    )
    if warm_start:
        _add_complete_hint(
            model,
            seed=seed,
            pool=pool,
            n_days=n_days,
            day_start_minute=day_start_minute,
            visit=visit,
            start=start,
            depot_vars=depot_vars,
            first_vars=first_vars,
            last_vars=last_vars,
            arc_vars=arc_vars,
            pick_vars=pick_vars,
            before_vars=before_vars,
        )

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    solver.parameters.num_search_workers = workers
    solver.parameters.cp_model_presolve = presolve
    status = solver.Solve(model)

    status_name = solver.StatusName(status)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        # No solution in time (or the hint was rejected): greedy is the safety net,
        # as the scheduler module promises. Never return an empty plan for this.
        logger.warning(
            "CP-SAT found no solution (%s) in %.1fs with %d worker(s); using the greedy plan (%d stops)",
            status_name, solver.WallTime(), workers, len(baseline.stops),
        )
        return CpSatResult(
            _with_unscheduled(baseline, all_pool), GREEDY_FALLBACK, baseline.total_score,
            baseline.total_score, solver.WallTime(),
        )

    stops: list[ScheduledStop] = []
    for d in range(n_days):
        placed = [
            (solver.Value(start[d][i]), i)
            for i in range(n)
            if solver.Value(visit[d][i])
        ]
        placed.sort()
        for stop in sorted(
            (s for s in locked_stops if s.day_index == d), key=lambda s: s.start_minute
        ):
            placed.append((stop.start_minute, -1))
        placed.sort()

        previous: Coordinate = home_base
        seq = 0
        for start_minute, index in placed:
            if index == -1:
                anchor = next(
                    s
                    for s in locked_stops
                    if s.day_index == d and s.start_minute == start_minute
                )
                stops.append(
                    ScheduledStop(
                        day_index=d,
                        seq=seq,
                        destination_id=anchor.destination_id,
                        name=anchor.name,
                        start_minute=anchor.start_minute,
                        end_minute=anchor.start_minute + anchor.duration_min,
                        travel_minutes_in=estimator(previous, anchor.location),
                        score=anchor.score,
                        locked=True,
                    )
                )
                previous = anchor.location
            else:
                candidate = pool[index]
                stops.append(
                    ScheduledStop(
                        day_index=d,
                        seq=seq,
                        destination_id=candidate.destination_id,
                        name=candidate.name,
                        start_minute=start_minute,
                        end_minute=start_minute + candidate.duration_min,
                        travel_minutes_in=estimator(previous, candidate.location),
                        score=candidate.score,
                    )
                )
                previous = candidate.location
            seq += 1

    scheduled_ids = {stop.destination_id for stop in stops}
    itinerary = Itinerary(
        stops=tuple(stops),
        unscheduled=tuple(c.destination_id for c in all_pool if c.destination_id not in scheduled_ids),
        total_score=sum(stop.score for stop in stops),
    )

    if itinerary.total_score < baseline.total_score - 1e-9:
        # Without presolve's bookkeeping the solver can stop on a solution worse
        # than the hint. The optimizer must never do worse than the heuristic.
        logger.warning(
            "CP-SAT result (%.3f, %s) is worse than greedy (%.3f); using the greedy plan",
            itinerary.total_score, status_name, baseline.total_score,
        )
        return CpSatResult(
            _with_unscheduled(baseline, all_pool), GREEDY_FALLBACK, baseline.total_score,
            solver.BestObjectiveBound() / SCORE_SCALE, solver.WallTime(),
        )

    return CpSatResult(
        itinerary=itinerary,
        status=status_name,
        objective=solver.ObjectiveValue() / SCORE_SCALE,
        best_bound=solver.BestObjectiveBound() / SCORE_SCALE,
        wall_time_s=solver.WallTime(),
    )


def schedule_trip_cpsat(
    candidates: Iterable[Candidate],
    *,
    days: Sequence[date],
    day_start_minute: int,
    day_end_minute: int,
    home_base: Coordinate,
    travel: TravelEstimator,
    locked: Iterable[LockedStop] = (),
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS,
    warm_start: bool = True,
) -> Itinerary:
    """Drop-in replacement for ``schedule_trip`` that discards solver detail."""
    return solve_trip(
        candidates,
        days=days,
        day_start_minute=day_start_minute,
        day_end_minute=day_end_minute,
        home_base=home_base,
        travel=travel,
        locked=locked,
        time_limit_seconds=time_limit_seconds,
        warm_start=warm_start,
    ).itinerary
