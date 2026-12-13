import json

from django.core.management.base import BaseCommand, CommandError

from routing.services import TripError, plan_trip


class Command(BaseCommand):
    help = 'Plan fuel stops end to end, e.g. plan_route "Chicago, IL" "Houston, TX"'

    def add_arguments(self, parser):
        parser.add_argument("start")
        parser.add_argument("finish")
        parser.add_argument("--json", action="store_true", help="Print the full result")

    def handle(self, *args, **opts):
        try:
            result = plan_trip(opts["start"], opts["finish"],
                               geometry="simplified" if opts["json"] else "none")
        except TripError as exc:
            raise CommandError(exc.message)

        if opts["json"]:
            self.stdout.write(json.dumps(result, indent=2))
            return
        meta = result["meta"]
        self.stdout.write(f"{result['start']['label']} -> {result['finish']['label']}")
        self.stdout.write(
            f"{result['distance_miles']} mi, {result['stations_considered']} stations near route, "
            f"{meta['routing_api_calls']} API calls, {meta['elapsed_ms']} ms"
        )
        for s in result["fuel_stops"]:
            self.stdout.write(
                f"  {s['stop']}. mile {s['mile_marker']:>7}  {s['name']} ({s['city']}, {s['state']})"
                f"  ${s['price_per_gallon']}  {s['gallons']} gal  ${s['cost']}"
            )
        self.stdout.write(
            f"Total: {result['total_gallons_purchased']} gal, ${result['total_fuel_cost']}"
        )
