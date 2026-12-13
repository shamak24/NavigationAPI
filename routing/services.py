"""One entry point used by the API, the map page and the CLI command."""

import hashlib
import time

import numpy as np
from django.core.cache import cache

from .optimizer import NoFeasiblePlan
from .ors import ORSClient, RoutingError
from .planner import plan_route_fuel

# Douglas-Peucker tolerance for the geometry returned to clients, in degrees
# (~0.0005 deg = ~50 m). Fuel planning always uses the full geometry.
SIMPLIFY_TOLERANCE_DEG = 0.0005


class TripError(Exception):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.message = message
        self.status = status


def plan_trip(start, finish, geometry: str = "simplified", client: ORSClient | None = None) -> dict:
    """geometry: "full", "simplified" (default) or "none"."""
    client = client or ORSClient()
    t0 = time.perf_counter()
    try:
        origin = client.resolve(start)
        destination = client.resolve(finish)
        route = client.directions(origin, destination)
        result = plan_route_fuel(route.coordinates, route.distance_miles)
    except RoutingError as exc:
        raise TripError(exc.message, exc.status)
    except NoFeasiblePlan as exc:
        raise TripError(str(exc), 422)

    coords = route.coordinates
    if geometry == "simplified":
        # Simplifying ~20k points takes ~0.2 s; do it once per route.
        first, last = coords[0], coords[-1]
        key = "simplified:" + hashlib.sha1(
            f"{len(coords)}|{first}|{last}|{route.distance_miles:.3f}".encode()
        ).hexdigest()
        coords = cache.get_or_set(
            key, lambda: simplify(route.coordinates, SIMPLIFY_TOLERANCE_DEG), 60 * 60 * 24
        )

    return {
        "start": {"query": start, "label": origin.label, "lat": origin.lat, "lng": origin.lng},
        "finish": {"query": finish, "label": destination.label,
                   "lat": destination.lat, "lng": destination.lng},
        "duration_hours": round(route.duration_seconds / 3600, 1),
        **result,
        "route": None if geometry == "none" else {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": coords},
            "properties": {"points": len(coords), "full_points": len(route.coordinates)},
        },
        "meta": {
            "routing_api_calls": client.calls,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        },
    }


def simplify(coords, tolerance: float) -> list:
    """Iterative Douglas-Peucker on [[lng, lat], ...]."""
    pts = np.asarray(coords, dtype=float)
    n = len(pts)
    if n < 3:
        return [list(p) for p in pts]
    keep = np.zeros(n, dtype=bool)
    keep[[0, -1]] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = pts[b] - pts[a]
        rel = pts[a + 1:b] - pts[a]
        length = np.hypot(*seg)
        if length == 0:
            dist = np.hypot(rel[:, 0], rel[:, 1])
        else:
            dist = np.abs(seg[0] * rel[:, 1] - seg[1] * rel[:, 0]) / length
        i = int(np.argmax(dist))
        if dist[i] > tolerance:
            mid = a + 1 + i
            keep[mid] = True
            stack += [(a, mid), (mid, b)]
    return [[round(x, 5), round(y, 5)] for x, y in pts[keep]]
