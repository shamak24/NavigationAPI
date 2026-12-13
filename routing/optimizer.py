"""Cheapest refuelling plan along a fixed route (the "gas station problem").

Pure Python with no Django, so it is easy to unit-test.

Greedy rule (optimal for one route, fixed tank, linear prices):
  At each stop, look ahead one full tank.
  * If a cheaper station is in reach, buy only enough to get there.
  * Otherwise, fill up and go to the cheapest station in reach.
  * If the destination is in reach and nothing ahead is cheaper, buy just
    enough to arrive.

The vehicle starts with a full tank. That fuel is modelled as a free
"station" at mile 0, so the same rule covers the start with no special case.
"""

from dataclasses import dataclass, field

EPS = 1e-9


class NoFeasiblePlan(Exception):
    """Some gap between stations (or the ends of the route) exceeds the range."""

    def __init__(self, at_mile: float, gap_miles: float):
        self.at_mile = at_mile
        self.gap_miles = gap_miles
        super().__init__(
            f"No fuel station within range after mile {at_mile:.0f} "
            f"(next fuel or destination is {gap_miles:.0f} miles away)."
        )


@dataclass(frozen=True)
class Candidate:
    key: object  # caller's identifier, returned untouched
    mile: float
    price: float  # $/gallon


@dataclass(frozen=True)
class Purchase:
    key: object
    mile: float
    price: float
    gallons: float

    @property
    def cost(self) -> float:
        return self.gallons * self.price


@dataclass
class FuelPlan:
    purchases: list[Purchase] = field(default_factory=list)

    @property
    def total_gallons(self) -> float:
        return sum(p.gallons for p in self.purchases)

    @property
    def total_cost(self) -> float:
        return sum(p.cost for p in self.purchases)


def plan_fuel_stops(
    candidates: list[Candidate],
    route_miles: float,
    range_miles: float,
    mpg: float,
) -> FuelPlan:
    """Return the cheapest set of purchases to drive route_miles.

    candidates may be in any order; any beyond the route are ignored. The
    tank starts full and ends as close to empty as the plan allows.
    """
    # At a given mile only the cheapest station matters.
    best_at_mile: dict[float, Candidate] = {}
    for c in candidates:
        if 0 <= c.mile <= route_miles and (
            c.mile not in best_at_mile or c.price < best_at_mile[c.mile].price
        ):
            best_at_mile[c.mile] = c
    start = Candidate(key=None, mile=0.0, price=0.0)  # the full starting tank
    stops = [start] + sorted(best_at_mile.values(), key=lambda c: (c.mile, c.price))

    plan = FuelPlan()
    fuel = 0.0  # miles of range in the tank on arrival at stops[i]
    i = 0
    while True:
        here = stops[i]
        reach = here.mile + range_miles

        # First station ahead (within one tank) cheaper than here.
        cheaper = next(
            (j for j in range(i + 1, len(stops))
             if stops[j].mile <= reach + EPS and stops[j].price < here.price),
            None,
        )
        if cheaper is None and route_miles <= reach + EPS:
            # Nothing cheaper before the end: buy just enough to finish.
            _buy(plan, here, route_miles - here.mile - fuel, mpg)
            return plan
        if cheaper is not None:
            target = cheaper
            fuel += _buy(plan, here, stops[target].mile - here.mile - fuel, mpg)
        else:
            # Everything in reach is pricier: fill up, go to the cheapest of them.
            in_reach = [j for j in range(i + 1, len(stops)) if stops[j].mile <= reach + EPS]
            if not in_reach:
                nxt = stops[i + 1].mile if i + 1 < len(stops) else route_miles
                raise NoFeasiblePlan(here.mile, nxt - here.mile)
            target = min(in_reach, key=lambda j: (stops[j].price, -stops[j].mile))
            fuel += _buy(plan, here, range_miles - fuel, mpg)

        fuel -= stops[target].mile - here.mile
        i = target


def _buy(plan: FuelPlan, stop: Candidate, miles: float, mpg: float) -> float:
    """Record buying `miles` worth of fuel at stop; returns miles bought."""
    if miles <= EPS:
        return 0.0
    if stop.key is not None:  # mile-0 starting tank is not a purchase
        plan.purchases.append(Purchase(stop.key, stop.mile, stop.price, miles / mpg))
    return miles


def consolidate_stops(
    plan: FuelPlan,
    route_miles: float,
    range_miles: float,
    mpg: float,
    min_saving: float,
) -> FuelPlan:
    """Drop stops that save less than `min_saving` dollars.

    The greedy plan is optimal to the cent but can include stops for under a
    gallon (e.g. topping up 8 miles after filling at a slightly cheaper
    station). A stop is removed by moving its gallons to the previous or the
    next purchase, whichever is cheaper, as long as the result is still
    feasible. Each removal is the one that costs least, until no removal is
    worth less than min_saving.
    """
    purchases = list(plan.purchases)
    while True:
        best = None  # (extra_cost, new_purchases)
        for k, p in enumerate(purchases):
            for n in (k - 1, k + 1):
                if not 0 <= n < len(purchases):
                    continue
                q = purchases[n]
                extra = p.gallons * (q.price - p.price)
                if extra >= min_saving or (best and extra >= best[0]):
                    continue
                trial = purchases[:]
                trial[n] = Purchase(q.key, q.mile, q.price, q.gallons + p.gallons)
                del trial[k]
                if _feasible(trial, route_miles, range_miles, mpg):
                    best = (extra, trial)
        if best is None:
            return FuelPlan(purchases)
        purchases = best[1]


def _feasible(purchases, route_miles, range_miles, mpg) -> bool:
    fuel, at = range_miles, 0.0  # starts full
    for p in purchases:
        fuel -= p.mile - at
        if fuel < -EPS:
            return False
        fuel += p.gallons * mpg
        if fuel > range_miles + EPS:
            return False
        at = p.mile
    return fuel - (route_miles - at) >= -EPS
