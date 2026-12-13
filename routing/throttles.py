"""Rate limits for route planning: each uncached request spends routing-API
quota, so limit each client and the whole service. Rates live in
REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] ("route", "route_global")."""

from rest_framework.throttling import AnonRateThrottle, SimpleRateThrottle


class RouteThrottle(AnonRateThrottle):
    """Per client IP."""

    scope = "route"


class GlobalRouteThrottle(SimpleRateThrottle):
    """One shared bucket for everyone, protecting the daily API quota."""

    scope = "route_global"

    def get_cache_key(self, request, view):
        return "throttle_route_global"


def throttle_wait(request) -> float | None:
    """For plain Django views: None if allowed, else seconds to wait."""
    waits = []
    for throttle in (RouteThrottle(), GlobalRouteThrottle()):
        if not throttle.allow_request(request, None):
            waits.append(throttle.wait() or 60)
    return max(waits) if waits else None
