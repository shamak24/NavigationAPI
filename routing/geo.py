"""Small, vectorised geometry helpers. All distances are in miles."""

import numpy as np

EARTH_RADIUS_MILES = 3958.8


def haversine_miles(lat1, lng1, lat2, lng2):
    """Great-circle distance; works on scalars or numpy arrays."""
    lat1, lng1, lat2, lng2 = map(np.radians, (lat1, lng1, lat2, lng2))
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))


def to_unit_xyz(lat, lng):
    """Lat/lng (degrees) -> points on the unit sphere, so a plain Euclidean
    KD-tree can do nearest-neighbour search without distortion."""
    lat, lng = np.radians(lat), np.radians(lng)
    return np.column_stack(
        (np.cos(lat) * np.cos(lng), np.cos(lat) * np.sin(lng), np.sin(lat))
    )


def chord_for_miles(miles: float) -> float:
    """Euclidean distance on the unit sphere matching a surface distance."""
    return 2 * np.sin(miles / EARTH_RADIUS_MILES / 2)


def chord_to_miles(chord):
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord / 2, 0, 1))


def densify(lats, lngs, max_step_miles: float = 1.0):
    """Insert points so no gap along the polyline exceeds max_step_miles.

    Returns (lats, lngs, cumulative_miles). Routing APIs leave long straight
    stretches with few vertices; densifying keeps "nearest route vertex"
    an accurate proxy for "nearest point on the route".
    """
    lats = np.asarray(lats, dtype=float)
    lngs = np.asarray(lngs, dtype=float)
    seg = haversine_miles(lats[:-1], lngs[:-1], lats[1:], lngs[1:])
    pieces = np.maximum(1, np.ceil(seg / max_step_miles).astype(int))

    # For each segment, fractions 0, 1/n, ..., (n-1)/n; the last vertex is
    # appended once at the end. Linear interpolation in lat/lng is fine at a
    # 1-mile step.
    seg_idx = np.repeat(np.arange(len(seg)), pieces)
    starts = np.repeat(np.cumsum(pieces) - pieces, pieces)
    frac = (np.arange(pieces.sum()) - starts) / pieces[seg_idx]
    out_lat = np.append(lats[seg_idx] + frac * (lats[seg_idx + 1] - lats[seg_idx]), lats[-1])
    out_lng = np.append(lngs[seg_idx] + frac * (lngs[seg_idx + 1] - lngs[seg_idx]), lngs[-1])

    steps = haversine_miles(out_lat[:-1], out_lng[:-1], out_lat[1:], out_lng[1:])
    cumulative = np.concatenate(([0.0], np.cumsum(steps)))
    return out_lat, out_lng, cumulative
