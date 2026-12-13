from unittest import mock

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from routing.ors import METERS_PER_MILE, ORSClient, Place, RoutingError


def response(status=200, payload=None):
    r = mock.Mock(status_code=status)
    r.json.return_value = payload or {}
    r.text = str(payload)
    return r


def geocode_payload(lng, lat, label, state=None):
    props = {"label": label}
    if state:
        props["region_a"] = state
    return {"features": [{"geometry": {"coordinates": [lng, lat]}, "properties": props}]}


ROUTE_PAYLOAD = {
    "features": [{
        "geometry": {"coordinates": [[-87.63, 41.88], [-90.0, 40.0], [-95.37, 29.76]]},
        "properties": {"summary": {"distance": 1000 * METERS_PER_MILE, "duration": 54000}},
    }]
}


# Tests must never touch (or clear) the real on-disk cache.
TEST_CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(ORS_PROFILE="driving-car", CACHES=TEST_CACHES)
class ORSClientTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.session = mock.Mock()
        self.client = ORSClient(api_key="test-key", session=self.session)

    def test_coordinates_need_no_api_call(self):
        a = self.client.resolve("41.88, -87.63")
        b = self.client.resolve({"lat": 29.76, "lng": -95.37})
        self.assertEqual((a.lat, a.lng, b.lat, b.lng), (41.88, -87.63, 29.76, -95.37))
        self.assertEqual(self.client.calls, 0)
        self.session.request.assert_not_called()

    def test_rejects_locations_outside_usa(self):
        with self.assertRaises(RoutingError):
            self.client.resolve("48.85,2.35")  # Paris
        with self.assertRaises(RoutingError):
            self.client.resolve({"lat": "x"})
        with self.assertRaises(RoutingError):
            self.client.resolve("")

    def test_geocode_parses_and_caches(self):
        self.session.request.return_value = response(
            payload=geocode_payload(-87.63, 41.88, "Chicago, IL, USA"))
        first = self.client.geocode("Chicago, IL")
        again = self.client.geocode("  chicago,   il ")  # same after normalising
        self.assertEqual(first, Place(41.88, -87.63, "Chicago, IL, USA"))
        self.assertEqual(again, first)
        self.assertEqual(self.client.calls, 1)
        method, url = self.session.request.call_args.args
        self.assertEqual((method, url == "https://api.heigit.org/pelias/v1/search"), ("GET", True))
        self.assertEqual(self.session.request.call_args.kwargs["params"]["boundary.country"], "US")
        self.assertEqual(self.session.request.call_args.kwargs["headers"]["Authorization"], "test-key")

    def test_non_us_region_rejected_without_api_call(self):
        with self.assertRaises(RoutingError) as ctx:
            self.client.resolve("Toronto, ON")
        self.assertEqual(ctx.exception.status, 400)
        self.session.request.assert_not_called()

    def test_match_in_wrong_state_rejected(self):
        self.session.request.return_value = response(
            payload=geocode_payload(-80.6, 40.5, "Toronto, OH, USA", state="OH"))
        with self.assertRaises(RoutingError) as ctx:
            self.client.resolve("Toronto, KS")
        self.assertEqual(ctx.exception.status, 404)

    def test_match_in_requested_state_accepted(self):
        self.session.request.return_value = response(
            payload=geocode_payload(-87.63, 41.88, "Chicago, IL, USA", state="IL"))
        self.assertEqual(self.client.resolve("Chicago, il").label, "Chicago, IL, USA")

    def test_geocode_not_found(self):
        self.session.request.return_value = response(payload={"features": []})
        with self.assertRaises(RoutingError) as ctx:
            self.client.geocode("Atlantis")
        self.assertEqual(ctx.exception.status, 404)

    def test_directions_parses_converts_and_caches(self):
        self.session.request.return_value = response(payload=ROUTE_PAYLOAD)
        a, b = Place(41.88, -87.63, "A"), Place(29.76, -95.37, "B")
        route = self.client.directions(a, b)
        self.client.directions(a, b)
        self.assertAlmostEqual(route.distance_miles, 1000)
        self.assertEqual(len(route.coordinates), 3)
        self.assertEqual(self.client.calls, 1)
        body = self.session.request.call_args.kwargs["json"]
        self.assertEqual(body["coordinates"], [[-87.63, 41.88], [-95.37, 29.76]])

    def test_place_names_cost_three_calls_total(self):
        self.session.request.side_effect = [
            response(payload=geocode_payload(-87.63, 41.88, "Chicago")),
            response(payload=geocode_payload(-95.37, 29.76, "Houston")),
            response(payload=ROUTE_PAYLOAD),
        ]
        start = self.client.resolve("Chicago, IL")
        end = self.client.resolve("Houston, TX")
        self.client.directions(start, end)
        self.assertEqual(self.client.calls, 3)

    def test_error_mapping(self):
        cases = [
            (response(429), 503),
            (response(403), 502),
            (response(404, {"error": {"code": 2010, "message": "Could not find routable point"}}), 422),
            (response(500), 502),
        ]
        a, b = Place(41.0, -87.0, "A"), Place(30.0, -95.0, "B")
        for resp, status in cases:
            cache.clear()
            self.session.request.return_value = resp
            with self.subTest(status=resp.status_code):
                with self.assertRaises(RoutingError) as ctx:
                    self.client.directions(a, b)
                self.assertEqual(ctx.exception.status, status)

    def test_network_failure(self):
        self.session.request.side_effect = requests.ConnectionError("down")
        with self.assertRaises(RoutingError) as ctx:
            self.client.geocode("Chicago")
        self.assertEqual(ctx.exception.status, 502)

    def test_missing_key(self):
        client = ORSClient(api_key="", session=self.session)
        with self.assertRaises(RoutingError) as ctx:
            client.geocode("Chicago")
        self.assertEqual(ctx.exception.status, 503)
        self.session.request.assert_not_called()
