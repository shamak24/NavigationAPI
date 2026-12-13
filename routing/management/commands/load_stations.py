import csv
import json
import time
from decimal import Decimal
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.gazetteer import Gazetteer
from routing.models import Station

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI",
    "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN",
    "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA",
    "WV", "WI", "WY",
}


class Command(BaseCommand):
    help = "Load the fuel price CSV into Station, geocoding each one offline by city."

    def add_arguments(self, parser):
        data = Path(settings.BASE_DIR) / "data"
        parser.add_argument("--csv", default=data / "fuel_prices.csv")
        parser.add_argument("--places", default=data / "2025_Gaz_place_national.txt")
        parser.add_argument("--cousubs", default=data / "2025_Gaz_cousubs_national.txt")
        parser.add_argument("--overrides", default=data / "geocode_overrides.json")
        parser.add_argument(
            "--fill-missing",
            action="store_true",
            help="One-time: geocode cities missing from the Gazetteer via Nominatim "
            "(1 request/second) and save them to the overrides file.",
        )

    def handle(self, *args, **opts):
        gazetteer = Gazetteer(opts["places"], opts["cousubs"])
        overrides_path = Path(opts["overrides"])
        overrides: dict[str, list[float]] = (
            json.loads(overrides_path.read_text()) if overrides_path.exists() else {}
        )

        # The file repeats some OPIS IDs (alternate names, different prices).
        # Keep one row per ID, at the cheapest price listed.
        best: dict[int, dict] = {}
        skipped_non_us = 0
        with open(opts["csv"], encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                row = {k: v.strip() for k, v in row.items()}
                if row["State"] not in US_STATES:
                    skipped_non_us += 1
                    continue
                opis_id = int(row["OPIS Truckstop ID"])
                row["price"] = Decimal(row["Retail Price"])
                if opis_id not in best or row["price"] < best[opis_id]["price"]:
                    best[opis_id] = row

        if opts["fill_missing"]:
            self._fill_missing(best.values(), gazetteer, overrides, overrides_path)

        stations, unmatched = [], []
        for opis_id, row in best.items():
            coords = gazetteer.lookup(row["City"], row["State"]) or overrides.get(
                _key(row["City"], row["State"])
            )
            if coords is None:
                unmatched.append(f'{row["City"]}, {row["State"]}')
                continue
            stations.append(
                Station(
                    opis_id=opis_id,
                    name=row["Truckstop Name"],
                    address=row["Address"],
                    city=row["City"],
                    state=row["State"],
                    rack_id=int(row["Rack ID"]) if row["Rack ID"] else None,
                    price=row["price"],
                    lat=coords[0],
                    lng=coords[1],
                )
            )

        with transaction.atomic():
            Station.objects.all().delete()
            Station.objects.bulk_create(stations, batch_size=1000)

        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(stations)} stations "
                f"({len(best)} unique US IDs, {skipped_non_us} Canadian rows skipped, "
                f"{len(unmatched)} not geocoded)."
            )
        )
        if unmatched:
            self.stdout.write("Not geocoded: " + "; ".join(sorted(set(unmatched))))

    def _fill_missing(self, rows, gazetteer, overrides, path):
        missing = sorted(
            {
                _key(r["City"], r["State"])
                for r in rows
                if gazetteer.lookup(r["City"], r["State"]) is None
                and _key(r["City"], r["State"]) not in overrides
            }
        )
        self.stdout.write(f"Geocoding {len(missing)} places via Nominatim...")
        session = requests.Session()
        session.headers["User-Agent"] = "fuel-route-planner/1.0 (one-time offline geocode)"
        for key in missing:
            city, state = key.split("|")
            resp = session.get(
                "https://nominatim.openstreetmap.org/search",
                params={"city": city, "state": state, "country": "USA",
                        "format": "json", "limit": 1},
                timeout=20,
            )
            hits = resp.json() if resp.ok else []
            if hits:
                overrides[key] = [float(hits[0]["lat"]), float(hits[0]["lon"])]
            time.sleep(1.1)  # Nominatim usage policy: max 1 request/second
        path.write_text(json.dumps(overrides, indent=1, sort_keys=True))


def _key(city: str, state: str) -> str:
    return f"{city.strip().title()}|{state}"
