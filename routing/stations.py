"""In-memory station index: loaded from the DB once per process, then every
request is pure numpy/scipy with no queries."""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.spatial import cKDTree

from . import geo
from .models import Station


@dataclass(frozen=True)
class RouteStation:
    """A station matched to the route."""

    station_id: int
    mile: float  # distance along the route where the driver turns off for it
    off_route_miles: float
    price: float


class StationIndex:
    def __init__(self, rows):
        # rows: iterable of (id, lat, lng, price)
        arr = np.array(list(rows), dtype=float).reshape(-1, 4)
        self.ids = arr[:, 0].astype(int)
        self.lats = arr[:, 1]
        self.lngs = arr[:, 2]
        self.prices = arr[:, 3]
        self.xyz = geo.to_unit_xyz(self.lats, self.lngs)

    @classmethod
    def from_db(cls) -> "StationIndex":
        return cls(Station.objects.values_list("id", "lat", "lng", "price"))

    def __len__(self):
        return len(self.ids)

    def along_route(self, route_lats, route_lngs, corridor_miles: float):
        """Stations within corridor_miles of the route, ordered by how far
        along the route they are.

        Returns (stations, route_length_miles).
        """
        lats, lngs, cumulative = geo.densify(route_lats, route_lngs)
        if not len(self):
            return [], float(cumulative[-1])

        # Cheap pre-filter: only stations inside the route's padded bounding
        # box go through the KD-tree query.
        pad_lat = corridor_miles / 69.0
        pad_lng = corridor_miles / (69.0 * max(np.cos(np.radians(np.abs(lats).max())), 0.1))
        mask = (
            (self.lats >= lats.min() - pad_lat) & (self.lats <= lats.max() + pad_lat)
            & (self.lngs >= lngs.min() - pad_lng) & (self.lngs <= lngs.max() + pad_lng)
        )
        candidates = np.flatnonzero(mask)
        if not len(candidates):
            return [], float(cumulative[-1])

        tree = cKDTree(geo.to_unit_xyz(lats, lngs))
        chord, vertex = tree.query(
            self.xyz[candidates], distance_upper_bound=geo.chord_for_miles(corridor_miles)
        )
        hit = np.isfinite(chord)
        found = [
            RouteStation(
                station_id=int(self.ids[i]),
                mile=float(cumulative[v]),
                off_route_miles=float(geo.chord_to_miles(c)),
                price=float(self.prices[i]),
            )
            for i, v, c in zip(candidates[hit], vertex[hit], chord[hit])
        ]
        found.sort(key=lambda s: (s.mile, s.price))
        return found, float(cumulative[-1])


@lru_cache(maxsize=1)
def get_index() -> StationIndex:
    return StationIndex.from_db()
