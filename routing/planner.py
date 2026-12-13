"""Turns a route geometry into a costed list of fuel stops."""

from django.conf import settings

from .models import Station
from .optimizer import Candidate, consolidate_stops, plan_fuel_stops
from .stations import get_index


def plan_route_fuel(coordinates, route_miles: float | None = None, index=None) -> dict:
    """coordinates: [[lng, lat], ...] (GeoJSON order) for the whole route.
    route_miles: the routing API's road distance, if known; mile markers
    are scaled to match it.

    Raises optimizer.NoFeasiblePlan if a gap exceeds the vehicle's range.
    """
    index = index or get_index()
    range_miles = settings.VEHICLE_RANGE_MILES
    mpg = settings.VEHICLE_MPG

    lngs = [c[0] for c in coordinates]
    lats = [c[1] for c in coordinates]
    on_route, polyline_miles = index.along_route(
        lats, lngs, settings.STATION_CORRIDOR_MILES
    )
    total_miles = route_miles or polyline_miles
    scale = total_miles / polyline_miles if polyline_miles else 1.0

    plan = plan_fuel_stops(
        [Candidate(key=s, mile=s.mile * scale, price=s.price) for s in on_route],
        route_miles=total_miles,
        range_miles=range_miles,
        mpg=mpg,
    )
    cheapest_cost = plan.total_cost
    plan = consolidate_stops(
        plan, total_miles, range_miles, mpg, settings.MIN_STOP_SAVING_DOLLARS
    )

    stations = Station.objects.in_bulk([p.key.station_id for p in plan.purchases])
    stops = []
    for n, p in enumerate(plan.purchases, start=1):
        st = stations[p.key.station_id]
        stops.append(
            {
                "stop": n,
                "opis_id": st.opis_id,
                "name": st.name,
                "address": st.address,
                "city": st.city,
                "state": st.state,
                "lat": st.lat,
                "lng": st.lng,
                "price_per_gallon": round(p.price, 3),
                "mile_marker": round(p.mile, 1),
                "off_route_miles": round(p.key.off_route_miles, 1),
                "gallons": round(p.gallons, 2),
                "cost": round(p.cost, 2),
            }
        )

    return {
        "distance_miles": round(total_miles, 1),
        "vehicle": {
            "range_miles": range_miles,
            "mpg": mpg,
            "tank_gallons": range_miles / mpg,
            "starts_with_full_tank": True,
        },
        "fuel_stops": stops,
        "total_gallons_purchased": round(plan.total_gallons, 2),
        "total_fuel_cost": round(plan.total_cost, 2),
        # Cost before dropping stops that saved under MIN_STOP_SAVING_DOLLARS.
        "cost_without_stop_consolidation": round(cheapest_cost, 2),
        "stations_considered": len(on_route),
    }
