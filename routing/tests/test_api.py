from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.test import APIClient

from routing.models import Station
from routing.ors import Place, Route, RoutingError
from routing.services import simplify
from routing.stations import get_index

from .test_planner import LAT, lng_at_mile

TEST_CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


class FakeORS:
    """Stands in for ORSClient: a straight 1,100-mile route due east."""

    def __init__(self, *args, **kwargs):
        self.calls = 0

    def resolve(self, value):
        if value == "Nowhere":
            raise RoutingError('Could not find "Nowhere" in the USA.', 404)
        self.calls += 0 if isinstance(value, dict) else 1
        return Place(LAT, -100.0, str(value))

    def directions(self, start, end):
        self.calls += 1
        coords = [[lng_at_mile(m), LAT] for m in range(0, 1101, 50)]
        return Route(coordinates=coords, distance_miles=1100, duration_seconds=16 * 3600)


@override_settings(CACHES=TEST_CACHES)
@mock.patch("routing.services.ORSClient", FakeORS)
class RouteApiTests(TestCase):
    def setUp(self):
        for opis, mile, price, name in [
            (1, 300, "4.00", "PRICEY A"), (2, 450, "3.00", "CHEAP B"),
            (3, 700, "3.50", "MID C"), (4, 950, "4.50", "PRICEY D"),
        ]:
            Station.objects.create(
                opis_id=opis, name=name, address="I-80", city="X", state="NE",
                price=Decimal(price), lat=LAT, lng=lng_at_mile(mile),
            )
        get_index.cache_clear()
        self.addCleanup(get_index.cache_clear)
        cache.clear()  # throttle counters live in the cache
        self.api = APIClient()

    def test_post_returns_stops_cost_route_and_map_url(self):
        resp = self.api.post("/api/route/", {"start": "A, NE", "finish": "B, NE"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual([s["name"] for s in body["fuel_stops"]], ["CHEAP B", "MID C"])
        self.assertAlmostEqual(body["total_fuel_cost"], 45 * 3.00 + 15 * 3.50, places=1)
        self.assertEqual(body["distance_miles"], 1100)
        self.assertEqual(body["route"]["geometry"]["type"], "LineString")
        self.assertEqual(body["meta"]["routing_api_calls"], 3)
        self.assertIn("/map/?start=A%2C+NE&finish=B%2C+NE", body["map_url"])

    def test_get_with_query_params(self):
        resp = self.api.get("/api/route/", {"start": "A, NE", "finish": "B, NE"},
                            HTTP_ACCEPT="application/json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["fuel_stops"]), 2)

    def test_coordinate_objects_and_no_geometry(self):
        resp = self.api.post("/api/route/", {
            "start": {"lat": LAT, "lng": -100}, "finish": {"lat": LAT, "lng": -80},
            "geometry": "none",
        }, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertIsNone(resp.json()["route"])
        self.assertEqual(resp.json()["meta"]["routing_api_calls"], 1)
        self.assertIn("start=40.0%2C-100.0", resp.json()["map_url"])

    def test_validation_errors(self):
        for payload in [{}, {"start": "A"}, {"start": "", "finish": "B"},
                        {"start": {"lat": 1}, "finish": "B"}, {"start": 5, "finish": "B"},
                        {"start": "A", "finish": "B", "geometry": "huge"}]:
            with self.subTest(payload=payload):
                resp = self.api.post("/api/route/", payload, format="json")
                self.assertEqual(resp.status_code, 400)
                self.assertIn("errors", resp.json())

    def test_routing_error_passes_status_through(self):
        resp = self.api.post("/api/route/", {"start": "Nowhere", "finish": "B"}, format="json")
        self.assertEqual(resp.status_code, 404)
        self.assertIn("Nowhere", resp.json()["error"])

    def test_infeasible_route_is_422(self):
        Station.objects.filter(name="CHEAP B").delete()
        Station.objects.filter(name="PRICEY A").delete()
        get_index.cache_clear()
        resp = self.api.post("/api/route/", {"start": "A", "finish": "B"}, format="json")
        self.assertEqual(resp.status_code, 422)
        self.assertIn("No fuel station within range", resp.json()["error"])

    def test_map_page_renders_route_and_stops(self):
        resp = self.client.get("/map/", {"start": "A, NE", "finish": "B, NE"})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("CHEAP B", html)
        self.assertIn('id="trip"', html)
        self.assertIn("leaflet", html)

    def test_map_page_shows_errors_and_empty_form(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        resp = self.client.get("/map/", {"start": "Nowhere", "finish": "B"})
        self.assertContains(resp, "Could not find", status_code=404)


    def test_api_rate_limit_returns_429_with_retry_after(self):
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES",
                               {"route": "2/hour", "route_global": "100/day"}):
            body = {"start": "A", "finish": "B", "geometry": "none"}
            codes = [self.api.post("/api/route/", body, format="json").status_code for _ in range(3)]
            resp = self.api.post("/api/route/", body, format="json")
        self.assertEqual(codes, [200, 200, 429])
        self.assertIn("Too many route requests", resp.json()["error"])
        self.assertIn("Retry-After", resp.headers)

    def test_global_limit_applies_across_clients(self):
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES",
                               {"route": "100/hour", "route_global": "1/day"}):
            body = {"start": "A", "finish": "B", "geometry": "none"}
            first = self.api.post("/api/route/", body, format="json", REMOTE_ADDR="10.0.0.1")
            second = self.api.post("/api/route/", body, format="json", REMOTE_ADDR="10.0.0.2")
        self.assertEqual((first.status_code, second.status_code), (200, 429))

    def test_map_page_is_rate_limited_too(self):
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES",
                               {"route": "1/hour", "route_global": "100/day"}):
            self.client.get("/map/", {"start": "A", "finish": "B"})
            resp = self.client.get("/map/", {"start": "A", "finish": "B"})
            empty_form = self.client.get("/")  # no route requested: never limited
        self.assertEqual(resp.status_code, 429)
        self.assertContains(resp, "Too many route requests", status_code=429)
        self.assertEqual(empty_form.status_code, 200)

    def test_healthz(self):
        resp = self.client.get("/healthz/")
        self.assertEqual(resp.json(), {"status": "ok", "stations": 4})
        Station.objects.all().delete()
        self.assertEqual(self.client.get("/healthz/").status_code, 503)


class SimplifyTests(TestCase):
    def test_keeps_ends_and_corners_drops_collinear(self):
        line = [[0, 0], [1, 0], [2, 0], [3, 0], [3, 1], [3, 2]]
        self.assertEqual(simplify(line, 0.01), [[0, 0], [3, 0], [3, 2]])

    def test_short_lines_unchanged(self):
        self.assertEqual(simplify([[1, 2], [3, 4]], 0.1), [[1, 2], [3, 4]])
