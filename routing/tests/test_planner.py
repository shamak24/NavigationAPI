from decimal import Decimal

import numpy as np
from django.test import SimpleTestCase, TestCase

from routing import geo
from routing.gazetteer import Gazetteer, _base_name, normalize
from routing.models import Station
from routing.optimizer import NoFeasiblePlan
from routing.planner import plan_route_fuel
from routing.stations import StationIndex

# A due-east route along latitude 40. One degree of longitude there is
# ~53 miles, so 0.5 miles off-route is ~0.0072 degrees of latitude.
LAT = 40.0
MILES_PER_LNG_DEG = 69.17 * np.cos(np.radians(LAT))


def lng_at_mile(mile, start_lng=-100.0):
    return start_lng + mile / MILES_PER_LNG_DEG


class GeoTests(SimpleTestCase):
    def test_haversine_known_distance(self):
        # Chicago -> New York, ~712 miles great-circle.
        d = geo.haversine_miles(41.8781, -87.6298, 40.7128, -74.0060)
        self.assertAlmostEqual(float(d), 712, delta=5)

    def test_densify_keeps_length_and_limits_step(self):
        lats, lngs, cum = geo.densify([LAT, LAT], [-100, lng_at_mile(100)], 1.0)
        self.assertAlmostEqual(cum[-1], 100, delta=0.5)
        self.assertLessEqual(np.diff(cum).max(), 1.0 + 1e-6)
        self.assertEqual((lats[0], lngs[-1]), (LAT, lng_at_mile(100)))


class GazetteerTests(SimpleTestCase):
    def test_base_name_strips_census_suffixes_only(self):
        self.assertEqual(_base_name("Abbeville city"), "Abbeville")
        self.assertEqual(_base_name("Prairie du Chien city"), "Prairie du Chien")
        self.assertEqual(
            _base_name("Nashville-Davidson metropolitan government (balance)"),
            "Nashville-Davidson",
        )
        self.assertEqual(_base_name("Autaugaville CCD"), "Autaugaville")

    def test_normalize_expands_abbreviations(self):
        self.assertEqual(normalize("St. Louis"), "SAINT LOUIS")
        self.assertEqual(normalize("Ft Worth"), "FORT WORTH")

    def test_lookup_with_alias_and_fuzzy(self):
        import tempfile, os

        rows = [
            "USPS|NAME|INTPTLAT|INTPTLONG",
            "TN|Nashville-Davidson metropolitan government (balance)|36.1|-86.7",
            "MO|St. Louis city|38.6|-90.2",
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("\n".join(rows))
        try:
            g = Gazetteer(fh.name)
            self.assertEqual(g.lookup("Nashville", "TN"), (36.1, -86.7))
            self.assertEqual(g.lookup("Saint Louis", "MO"), (38.6, -90.2))
            self.assertIsNone(g.lookup("Nowhere", "MO"))
        finally:
            os.unlink(fh.name)


class StationIndexTests(SimpleTestCase):
    def test_corridor_filter_and_mile_markers(self):
        index = StationIndex([
            (1, LAT, lng_at_mile(100), 3.0),            # on route at mile 100
            (2, LAT + 0.0725, lng_at_mile(300), 3.0),   # ~5 mi off route
            (3, LAT + 0.5, lng_at_mile(200), 3.0),      # ~35 mi off: excluded
            (4, 45.0, -80.0, 3.0),                      # far away
        ])
        found, length = index.along_route(
            [LAT, LAT], [lng_at_mile(0), lng_at_mile(400)], corridor_miles=10
        )
        self.assertAlmostEqual(length, 400, delta=1)
        self.assertEqual([s.station_id for s in found], [1, 2])
        self.assertAlmostEqual(found[0].mile, 100, delta=1)
        self.assertAlmostEqual(found[1].mile, 300, delta=1)
        self.assertAlmostEqual(found[1].off_route_miles, 5, delta=0.5)


class PlannerTests(TestCase):
    def setUp(self):
        def add(opis, mile, price, name):
            return Station.objects.create(
                opis_id=opis, name=name, address="I-80", city="X", state="NE",
                price=Decimal(price), lat=LAT, lng=lng_at_mile(mile),
            )

        add(1, 300, "4.00", "PRICEY A")
        add(2, 450, "3.00", "CHEAP B")
        add(3, 700, "3.50", "MID C")
        add(4, 950, "4.50", "PRICEY D")
        self.route = [[lng_at_mile(m), LAT] for m in (0, 400, 1100)]
        self.index = StationIndex.from_db()

    def test_full_plan(self):
        result = plan_route_fuel(self.route, route_miles=1100, index=self.index)
        names = [s["name"] for s in result["fuel_stops"]]
        # Full tank reaches 500: go to cheapest in reach (450). From 450 nothing
        # cheaper is within 500, so fill there and go to the cheapest in reach
        # (700); then buy just enough at 700 to finish.
        self.assertEqual(names, ["CHEAP B", "MID C"])
        self.assertEqual(result["distance_miles"], 1100)
        self.assertEqual(result["stations_considered"], 4)
        expected = 45 * 3.00 + (1100 - 700 - 250) / 10 * 3.50
        self.assertAlmostEqual(result["total_fuel_cost"], expected, places=1)
        self.assertAlmostEqual(
            result["total_gallons_purchased"],
            sum(s["gallons"] for s in result["fuel_stops"]),
            places=1,
        )

    def test_infeasible_route_raises(self):
        far = [[lng_at_mile(m), LAT] for m in (0, 2000)]
        with self.assertRaises(NoFeasiblePlan):
            plan_route_fuel(far, index=self.index)
