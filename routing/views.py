from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services import TripError, plan_trip


class RouteView(APIView):
    """Plan the cheapest fuel stops between two US locations.

    POST {"start": "Chicago, IL", "finish": "Houston, TX"}
    GET  ?start=Chicago, IL&finish=Houston, TX
    Optional: "geometry": "simplified" (default) | "full" | "none"
    """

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
    """HTML page drawing the route and fuel stops with Leaflet + OpenStreetMap.
    Uses the same cached planning as the API, so it adds no routing calls."""
    start = request.GET.get("start", "").strip()
    finish = request.GET.get("finish", "").strip()
    context = {"start": start, "finish": finish, "result": None, "error": None}
    if start and finish:
        try:
            context["result"] = plan_trip(start, finish, geometry="simplified")
        except TripError as exc:
            context["error"] = exc.message
    return render(request, "routing/map.html", context)


def _as_query(location) -> str:
    if isinstance(location, dict):
        return f'{location["lat"]},{location["lng"]}'
    return location
