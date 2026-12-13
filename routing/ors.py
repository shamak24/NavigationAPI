"""OpenRouteService client: geocoding and driving directions.

API calls per request:
  * 1 call (directions) when both ends are given as coordinates;
  * up to 3 calls (2 geocodes + 1 directions) for place names.
Geocodes and routes are cached, so repeated queries cost 0 calls.
"""

import hashlib
import logging
import re
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from .us_states import US_STATES

log = logging.getLogger(__name__)

# api.openrouteservice.org was retired on 2026-11-24 in favour of
# api.heigit.org/<service>/<version>/ (same keys, same response formats).
BASE_URL = "https://api.heigit.org"
GEOCODE_PATH = "/pelias/v1/search"
DIRECTIONS_PATH = "/openrouteservice/v2/directions/{profile}/geojson"
TIMEOUT_SECONDS = 15
CACHE_SECONDS = 60 * 60 * 24
METERS_PER_MILE = 1609.344

# Generous box around the 50 states (incl. Alaska and Hawaii).
_US_BOUNDS = {"lat": (18.0, 72.0), "lng": (-180.0, -66.0)}
_REGION_SUFFIX = re.compile(r",\s*([A-Za-z]{2})\s*$")
_LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


class RoutingError(Exception):
    """A problem the client should see, with the HTTP status to return."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Place:
    lat: float
    lng: float
    label: str


@dataclass(frozen=True)
class Route:
    coordinates: list  # [[lng, lat], ...]
    distance_miles: float
    duration_seconds: float


class ORSClient:
    def __init__(self, api_key: str | None = None, session: requests.Session | None = None):
        self.api_key = api_key if api_key is not None else settings.ORS_API_KEY
        self.session = session or requests.Session()
        self.calls = 0  # external API calls made by this client

    # ---- public -----------------------------------------------------------

    def resolve(self, value) -> Place:
        """Accepts "City, ST" / any address, "lat,lng", or {"lat":..,"lng":..}."""
        if isinstance(value, dict):
            try:
                return self._check_us(Place(float(value["lat"]), float(value["lng"]), "coordinates"))
            except (KeyError, TypeError, ValueError):
                raise RoutingError('Coordinates must look like {"lat": 41.88, "lng": -87.63}.')
        if not isinstance(value, str) or not value.strip():
            raise RoutingError("Location must be a non-empty string or {lat, lng} object.")
        m = _LATLNG.match(value)
        if m:
            return self._check_us(Place(float(m[1]), float(m[2]), value.strip()))
        return self.geocode(value)

    def geocode(self, text: str) -> Place:
        # "Toronto, ON" must not quietly become Toronto, Ohio: a trailing
        # two-letter region has to be a US state, and the match must be in it.
        region = _REGION_SUFFIX.search(text)
        wanted_state = region[1].upper() if region else None
        if wanted_state and wanted_state not in US_STATES:
            raise RoutingError(f'"{text}" is not within the USA.')

        key = "geocode:" + _digest(" ".join(text.lower().split()))
        cached = cache.get(key)
        if cached:
            return cached

        data = self._request(
            "GET",
            GEOCODE_PATH,
            params={"text": text, "boundary.country": "US", "size": 1},
        )
        features = data.get("features") or []
        if not features:
            raise RoutingError(f'Could not find "{text}" in the USA.', 404)
        props = features[0].get("properties", {})
        found_state = props.get("region_a")
        if wanted_state and found_state and found_state.upper() != wanted_state:
            raise RoutingError(f'Could not find "{text}" in the USA.', 404)
        lng, lat = features[0]["geometry"]["coordinates"][:2]
        place = self._check_us(Place(lat, lng, props.get("label", text)))
        cache.set(key, place, CACHE_SECONDS)
        return place

    def directions(self, start: Place, end: Place) -> Route:
        key = "route:" + _digest(
            f"{settings.ORS_PROFILE}|{start.lat:.5f},{start.lng:.5f}|{end.lat:.5f},{end.lng:.5f}"
        )
        cached = cache.get(key)
        if cached:
            return cached

        data = self._request(
            "POST",
            DIRECTIONS_PATH.format(profile=settings.ORS_PROFILE),
            json={
                "coordinates": [[start.lng, start.lat], [end.lng, end.lat]],
                "instructions": False,
            },
        )
        try:
            feature = data["features"][0]
            summary = feature["properties"]["summary"]
            route = Route(
                coordinates=feature["geometry"]["coordinates"],
                distance_miles=summary["distance"] / METERS_PER_MILE,
                duration_seconds=summary.get("duration", 0.0),
            )
        except (KeyError, IndexError, TypeError):
            raise RoutingError("Unexpected response from the routing service.", 502)
        cache.set(key, route, CACHE_SECONDS)
        return route

    # ---- internals --------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs) -> dict:
        if not self.api_key:
            raise RoutingError(
                "Routing is not configured: set ORS_API_KEY in .env.", 503
            )
        self.calls += 1
        try:
            resp = self.session.request(
                method,
                BASE_URL + path,
                headers={"Authorization": self.api_key, "Accept": "application/json, application/geo+json"},
                timeout=TIMEOUT_SECONDS,
                **kwargs,
            )
        except requests.RequestException as exc:
            log.warning("ORS request failed: %s", exc)
            raise RoutingError("The routing service could not be reached.", 502)

        if resp.status_code == 200:
            return resp.json()
        if resp.status_code == 429:
            raise RoutingError("Routing service rate limit reached; try again shortly.", 503)
        if resp.status_code in (401, 403):
            raise RoutingError("Routing service rejected the API key.", 502)
        message = _ors_error_message(resp)
        log.warning("ORS %s %s -> %s: %s", method, path, resp.status_code, message)
        if resp.status_code in (400, 404):
            # e.g. 2010 "could not find routable point", 2004 route too long
            raise RoutingError(f"No drivable route found: {message}", 422)
        raise RoutingError("The routing service returned an error.", 502)

    @staticmethod
    def _check_us(place: Place) -> Place:
        (lat_lo, lat_hi), (lng_lo, lng_hi) = _US_BOUNDS["lat"], _US_BOUNDS["lng"]
        if not (lat_lo <= place.lat <= lat_hi and lng_lo <= place.lng <= lng_hi):
            raise RoutingError(f"{place.label} is not within the USA.")
        return place


def _ors_error_message(resp) -> str:
    try:
        err = resp.json().get("error")
        return err.get("message", str(err)) if isinstance(err, dict) else str(err)
    except ValueError:
        return resp.text[:200]


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()
