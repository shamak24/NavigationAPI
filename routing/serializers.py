from rest_framework import serializers


class LocationField(serializers.JSONField):
    """A place name / "lat,lng" string, or a {"lat": .., "lng": ..} object."""

    def to_internal_value(self, data):
        data = super().to_internal_value(data)
        if isinstance(data, str):
            if not data.strip():
                raise serializers.ValidationError("May not be blank.")
            if len(data) > 200:
                raise serializers.ValidationError("Too long (200 characters max).")
            return data.strip()
        if isinstance(data, dict) and set(data) == {"lat", "lng"}:
            try:
                return {"lat": float(data["lat"]), "lng": float(data["lng"])}
            except (TypeError, ValueError):
                pass
        raise serializers.ValidationError(
            'Use a place name ("Chicago, IL"), "lat,lng", or {"lat": 41.88, "lng": -87.63}.'
        )


class RouteRequestSerializer(serializers.Serializer):
    start = LocationField()
    finish = LocationField()
    geometry = serializers.ChoiceField(
        choices=["simplified", "full", "none"], default="simplified", required=False
    )
