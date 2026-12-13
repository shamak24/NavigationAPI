from urllib.parse import urlencode

import math

from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Station
from .serializers import RouteRequestSerializer
from .services import TripError, plan_trip
from .throttles import GlobalRouteThrottle, RouteThrottle, throttle_wait


class RouteView(APIView):
    """Plan the cheapest fuel stops between two US locations.

    POST {"start": "Chicago, IL", "finish": "Houston, TX"}
    GET  ?start=Chicago, IL&finish=Houston, TX
    Optional: "geometry": "simplified" (default) | "full" | "none"
    """

    throttle_classes = [RouteThrottle, GlobalRouteThrottle]

    def handle_exception(self, exc):
        # Same {"error": ...} shape as every other failure, plus Retry-After.
        if isinstance(exc, exceptions.Throttled):
            wait = math.ceil(exc.wait or 60)
            return Response(
                {"error": f"Too many route requests; try again in {wait} seconds."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(wait)},
            )
        return super().handle_exception(exc)

    def post(self, request):
        return self._plan(request, request.data)

    def get(self, request):
        # Plain dict: a QueryDict makes JSONField try to parse "Chicago, IL" as JSON.
        return self._plan(request, request.query_params.dict())

    def _plan(self, request, data):
        serializer = RouteRequestSerializer(data=data)
        if not serializer.is_valid():
            return Response({"errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)
        params = serializer.validated_data
        try:
            result = plan_trip(params["start"], params["finish"], geometry=params["geometry"])
        except TripError as exc:
            return Response({"error": exc.message}, status=exc.status)
        result["map_url"] = request.build_absolute_uri(
            reverse("route-map") + "?" + urlencode(
                {"start": _as_query(params["start"]), "finish": _as_query(params["finish"])}
            )
        )
        return Response(result)


def map_view(request):
    """HTML page drawing the route and fuel stops with Leaflet. Uses the same
    cached planning as the API, so opening a map_url adds no routing calls."""
    start = request.GET.get("start", "").strip()
    finish = request.GET.get("finish", "").strip()
    context = {"start": start, "finish": finish, "result": None, "error": None}
    status_code = 200
    if start and finish:
        wait = throttle_wait(request)
        if wait is not None:
            context["error"] = f"Too many route requests; try again in {math.ceil(wait)} seconds."
            return render(request, "routing/map.html", context, status=429)
        try:
            context["result"] = plan_trip(start, finish, geometry="simplified")
        except TripError as exc:
            context["error"] = exc.message
            status_code = exc.status
    return render(request, "routing/map.html", context, status=status_code)


def healthz(request):
    """For Render's health check: the app is up and station data is loaded."""
    stations = Station.objects.count()
    return JsonResponse(
        {"status": "ok" if stations else "no station data", "stations": stations},
        status=200 if stations else 503,
    )


def _as_query(location) -> str:
    if isinstance(location, dict):
        return f'{location["lat"]},{location["lng"]}'
    return location
