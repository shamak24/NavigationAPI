import random
from functools import lru_cache

from django.test import SimpleTestCase

from routing.optimizer import (
    Candidate,
    NoFeasiblePlan,
    _feasible,
    consolidate_stops,
    plan_fuel_stops,
)

RANGE, MPG = 500, 10


def plan(stations, miles, range_miles=RANGE, mpg=MPG):
    cands = [Candidate(key=f"s{m}", mile=m, price=p) for m, p in stations]
    return plan_fuel_stops(cands, miles, range_miles, mpg)


class GreedyRuleTests(SimpleTestCase):
    def test_short_trip_needs_no_fuel(self):
        result = plan([(100, 3.0), (200, 2.0)], 450)
        self.assertEqual(result.purchases, [])
        self.assertEqual(result.total_cost, 0)

    def test_buys_only_enough_to_finish(self):
        # 700 mi: the full tank covers 500, so buy 200 mi (20 gal) somewhere.
        # The station at 450 is cheapest and in reach.
        result = plan([(300, 4.0), (450, 3.0)], 700)
        self.assertEqual([p.key for p in result.purchases], ["s450"])
        self.assertAlmostEqual(result.total_gallons, 20)
        self.assertAlmostEqual(result.total_cost, 60)

    def test_buys_just_enough_to_reach_cheaper_station(self):
        # Must stop at 400 (expensive) to reach 800 (cheap), so buy only the
        # minimum at 400, then the rest at 800.
        result = plan([(400, 5.0), (800, 2.0)], 1200)
        by_key = {p.key: p for p in result.purchases}
        self.assertAlmostEqual(by_key["s400"].gallons, 30)  # 400 left -> 800
        self.assertAlmostEqual(by_key["s800"].gallons, 40)  # 800 -> 1200
        self.assertAlmostEqual(result.total_cost, 30 * 5 + 40 * 2)

    def test_fills_up_at_cheap_station_before_expensive_stretch(self):
        result = plan([(450, 2.0), (900, 5.0)], 1300)
        by_key = {p.key: p for p in result.purchases}
        # Fill at 450 (to 500 mi range = 45 gal), then top up at 900.
        self.assertAlmostEqual(by_key["s450"].gallons, 45)
        self.assertAlmostEqual(by_key["s900"].gallons, 35)

    def test_picks_cheapest_at_same_mile(self):
        result = plan([(450, 4.0), (450, 3.0)], 700)
        self.assertEqual(len(result.purchases), 1)
        self.assertEqual(result.purchases[0].price, 3.0)

    def test_ignores_stations_past_destination(self):
        result = plan([(450, 4.0), (900, 1.0)], 700)
        self.assertEqual([p.key for p in result.purchases], ["s450"])

    def test_gap_larger_than_range_raises(self):
        with self.assertRaises(NoFeasiblePlan) as ctx:
            plan([(400, 3.0), (1000, 3.0)], 1200)
        self.assertEqual(ctx.exception.at_mile, 400)

    def test_no_stations_on_long_route_raises(self):
        with self.assertRaises(NoFeasiblePlan):
            plan([], 600)

    def test_every_leg_within_range(self):
        stations = [(m, 3.0 + (m % 7) / 10) for m in range(50, 3000, 90)]
        result = plan(stations, 3000)
        fuel = RANGE
        last = 0
        for p in result.purchases:
            fuel -= p.mile - last
            self.assertGreaterEqual(fuel, -1e-6)
            fuel += p.gallons * MPG
            self.assertLessEqual(fuel, RANGE + 1e-6)
            last = p.mile
        self.assertGreaterEqual(fuel - (3000 - last), -1e-6)


def brute_force_cost(stations, miles, range_miles):
    """Exact minimum cost by DP over (stop, whole miles of fuel). mpg = 1."""
    stops = sorted(stations)
    marks = [0] + [m for m, _ in stops] + [miles]
    prices = [None] + [p for _, p in stops]

    @lru_cache(maxsize=None)
    def best(i, fuel):
        if i == len(marks) - 1:
            return 0.0
        gap = marks[i + 1] - marks[i]
        options = []
        max_buy = range_miles - fuel if prices[i] is not None else 0
        for buy in range(max_buy + 1):
            if fuel + buy >= gap:
                cost = buy * prices[i] if buy else 0.0
                options.append(cost + best(i + 1, fuel + buy - gap))
        return min(options, default=float("inf"))

    return best(0, range_miles)


class OptimalityTests(SimpleTestCase):
    def test_matches_brute_force_on_random_routes(self):
        rng = random.Random(42)
        checked = 0
        for _ in range(300):
            range_miles = 10
            miles = rng.randint(5, 40)
            stations = {
                rng.randint(1, miles - 1): round(rng.uniform(2, 6), 2)
                for _ in range(rng.randint(0, 10))
            }
            stations = list(stations.items())
            expected = brute_force_cost(stations, miles, range_miles)
            try:
                got = plan(stations, miles, range_miles=range_miles, mpg=1).total_cost
            except NoFeasiblePlan:
                self.assertEqual(expected, float("inf"))
                continue
            self.assertAlmostEqual(got, expected, places=6, msg=(stations, miles))
            checked += 1
        self.assertGreater(checked, 100)


class ConsolidationTests(SimpleTestCase):
    def test_drops_tiny_top_up_right_after_fill(self):
        # Greedy fills at 450 ($3.00), then tops up 0.8 gal at 458 ($3.01)
        # because 458 is the cheapest in reach. Not worth a stop.
        stations = [(450, 3.00), (458, 3.01), (900, 3.50)]
        greedy = plan(stations, 1300)
        self.assertIn("s458", [p.key for p in greedy.purchases])
        merged = consolidate_stops(greedy, 1300, RANGE, MPG, min_saving=5)
        self.assertNotIn("s458", [p.key for p in merged.purchases])
        self.assertTrue(_feasible(merged.purchases, 1300, RANGE, MPG))
        self.assertLess(merged.total_cost - greedy.total_cost, 5)
        self.assertAlmostEqual(merged.total_gallons, greedy.total_gallons)

    def test_keeps_stops_that_save_real_money(self):
        greedy = plan([(400, 5.0), (800, 2.0)], 1200)
        merged = consolidate_stops(greedy, 1200, RANGE, MPG, min_saving=5)
        self.assertEqual(len(merged.purchases), 2)

    def test_never_breaks_feasibility(self):
        rng = random.Random(7)
        for _ in range(200):
            miles = rng.randint(600, 3000)
            stations = [(rng.uniform(1, miles), rng.uniform(2.7, 4.5))
                        for _ in range(rng.randint(5, 60))]
            try:
                greedy = plan(stations, miles)
            except NoFeasiblePlan:
                continue
            merged = consolidate_stops(greedy, miles, RANGE, MPG, min_saving=5)
            self.assertTrue(_feasible(merged.purchases, miles, RANGE, MPG))
            self.assertLessEqual(len(merged.purchases), len(greedy.purchases))
            self.assertAlmostEqual(merged.total_gallons, greedy.total_gallons)
