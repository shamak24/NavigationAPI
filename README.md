# Fuel Route Planner API

A Django API that takes a start and finish location in the USA and returns the
route, the most cost-effective places to refuel along it, and the total fuel
cost. The vehicle has a 500-mile range and gets 10 MPG.

- **Fast:** our own work takes about 30 ms per route. Repeated queries are
  served from cache in under 100 ms, even coast to coast.
- **Few routing calls:** 1 call when both ends are coordinates, at most 3 for
  place names (2 geocodes and 1 route), and 0 for any repeated query.
- **Optimal:** fuel stops are chosen with the greedy "gas station problem"
  rule. A test checks it against an exhaustive search.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # then set ORS_API_KEY (free: openrouteservice.org/dev/#/signup);
                                  # keep DJANGO_DEBUG=1 for local development
python manage.py migrate
python manage.py load_stations    # ~4 s, offline
python manage.py runserver
```

Then:

- **API:** `POST http://localhost:8000/api/route/`
- **Map:** http://localhost:8000/ (form) or the `map_url` returned by the API
- **CLI:** `python manage.py plan_route "Chicago, IL" "Houston, TX"`
- **Tests:** `python manage.py test routing` (47 tests, no network needed)

## API

### `POST /api/route/`

```json
{ "start": "Chicago, IL", "finish": "Houston, TX" }
```

| Field | Type | Notes |
|---|---|---|
| `start`, `finish` | string or object | A place name (`"Chicago, IL"`), a `"lat,lng"` string, or `{"lat": 41.88, "lng": -87.63}`. Must be in the USA. |
| `geometry` | string, optional | `simplified` (default, about 2–3k points), `full` (every point from the router) or `none`. |

`GET /api/route/?start=Chicago, IL&finish=Houston, TX` works too.

### Response

A real response for Chicago → Houston, served from cache (the route line is trimmed here):

```json
{
  "start":  { "query": "Chicago, IL", "label": "Chicago, IL, USA", "lat": 41.87897, "lng": -87.66063 },
  "finish": { "query": "Houston, TX", "label": "Houston, TX, USA", "lat": 29.784753, "lng": -95.361416 },
  "duration_hours": 17.6,
  "distance_miles": 1081.6,
  "vehicle": { "range_miles": 500, "mpg": 10, "tank_gallons": 50.0, "starts_with_full_tank": true },
  "fuel_stops": [
    {
      "stop": 1, "opis_id": 69861, "name": "HUCKS FOOD & FUEL #379",
      "address": "I-57, EXIT 53", "city": "Marion", "state": "IL",
      "lat": 37.734445, "lng": -88.941164,
      "price_per_gallon": 2.929, "mile_marker": 318.4, "off_route_miles": 1.0,
      "gallons": 29.4, "cost": 86.11
    },
    {
      "stop": 2, "opis_id": 72594, "name": "Quiktrip #7900",
      "address": "I-30 & FM-989", "city": "Texarkana", "state": "TX",
      "lat": 33.449204, "lng": -94.085008,
      "price_per_gallon": 2.857, "mile_marker": 794.0, "off_route_miles": 0.5,
      "gallons": 28.76, "cost": 82.19
    }
  ],
  "total_gallons_purchased": 58.16,
  "total_fuel_cost": 168.3,
  "cost_without_stop_consolidation": 167.48,
  "stations_considered": 178,
  "route": {
    "type": "Feature",
    "geometry": { "type": "LineString", "coordinates": [[-87.66063, 41.87899], "..."] },
    "properties": { "points": 733, "full_points": 6972 }
  },
  "meta": { "routing_api_calls": 0, "elapsed_ms": 108 },
  "map_url": "http://localhost:8000/map/?start=Chicago%2C+IL&finish=Houston%2C+TX"
}
```

`route` is GeoJSON, so it can be pasted into geojson.io or drawn by any map
library. `map_url` opens an interactive map of the route and its stops.

### Errors

Every error response is JSON: `{"error": "..."}`, or `{"errors": {...}}` for invalid input.

| Status | When |
|---|---|
| 400 | Missing or invalid input, or a location outside the USA (`"Toronto, ON"`) |
| 404 | Place not found |
| 422 | No drivable route, or a gap between stations longer than 500 miles |
| 429 | Rate limit reached (see `Retry-After`) |
| 502 / 503 | Routing service unreachable, rate-limited or misconfigured |

## How it works

```
start, finish ──► resolve (geocode, cached) ──► directions (1 call, cached)
                                                     │ route polyline
                                                     ▼
          in-memory station index ──► stations within 10 mi of the route,
          (6,621 US stations,           each with a mile marker
           KD-tree)                          │
                                             ▼
                                  greedy optimizer ──► consolidate tiny stops
                                                               │
                                                               ▼
                                                    JSON + GeoJSON + map URL
```

1. **Station data, geocoded offline** (`load_stations`). The CSV has no
   coordinates, and its addresses are highway exits (`I-44, EXIT 283 & US-69`).
   So each station is placed at its city's centre:
   - Coordinates come from the US Census Gazetteer files in `data/`.
   - About 125 small unincorporated places (Breezewood PA, Jean NV) aren't in
     the Census lists. They were geocoded once with OpenStreetMap's Nominatim and
     saved to `data/geocode_overrides.json`.
   - Canadian rows are dropped. Duplicate station IDs keep their lowest price.
   - Result: 6,621 of 6,626 US stations placed. Requests never geocode stations.
2. **Routing** ([routing/ors.py](routing/ors.py)) uses
   [OpenRouteService](https://openrouteservice.org), now served from
   `api.heigit.org`. Geocodes and routes are cached in a file cache for 24 h.
3. **Stations along the route** ([routing/stations.py](routing/stations.py)):
   - The route is densified to 1-mile steps.
   - Stations within 10 miles of it are found with a KD-tree on unit-sphere
     coordinates.
   - Each station gets a *mile marker*: how far along the route it sits.
4. **Choosing stops** ([routing/optimizer.py](routing/optimizer.py)):
   - At each stop, if a cheaper station is within 500 miles, buy just enough
     to reach it.
   - Otherwise, fill up and go to the cheapest station in reach.
   - This rule is optimal for a fixed route. The starting full tank is modelled
     as a free station at mile 0, so the start needs no special case.
5. **Dropping tiny stops.** The cost-optimal plan sometimes stops for half a
   gallon to save a few cents. A stop is dropped if moving its fuel to the
   previous or next stop costs under $5 (`MIN_STOP_SAVING_DOLLARS`). The cost
   before this step is returned as `cost_without_stop_consolidation`.

## Assumptions

- The vehicle **starts with a full tank** (50 gal), and `total_fuel_cost`
  counts only the fuel bought along the way. It arrives with the tank as empty
  as the plan allows.
- Stations are placed at their city's centre, not the exact exit. The extra
  miles to reach a station off the route are not added to the cost.
- Prices come from the provided file. When a station is listed more than once,
  the lowest price is used.
- Routing uses the `driving-car` profile. Set `ORS_PROFILE=driving-hgv` in
  `.env` for truck routing.

## Settings (`config/settings.py`)

| Setting | Default | Meaning |
|---|---|---|
| `VEHICLE_RANGE_MILES` | 500 | Range on a full tank |
| `VEHICLE_MPG` | 10 | Fuel economy |
| `STATION_CORRIDOR_MILES` | 10 | Maximum distance a station can be off the route |
| `MIN_STOP_SAVING_DOLLARS` | 5.0 | A stop saving less than this is merged into a neighbouring stop |

**What production mode does** (whenever `DJANGO_DEBUG` isn't `1`):
- The app refuses to start without `DJANGO_SECRET_KEY`, and debug pages are off.
- HTTPS is enforced: HTTP redirects to HTTPS, and HSTS and secure cookies are
  on. Render's TLS proxy is trusted through `X-Forwarded-Proto`.
- The Render hostname is added to `ALLOWED_HOSTS` automatically. Add a custom
  domain with `DJANGO_ALLOWED_HOSTS`.
- Static files (admin and browsable-API CSS) are served by whitenoise.
- Route planning is rate-limited to protect the routing quota: **60 requests
  per hour per client** and **1,000 per day overall**. Change these with
  `ROUTE_RATE_PER_CLIENT` / `ROUTE_RATE_GLOBAL`, e.g. `100/hour`. Over the
  limit, the API returns 429 with `Retry-After`.

**Free plan notes**
- The service sleeps after about 15 minutes without traffic. The first request
  after that takes about a minute while it wakes up.
- The disk isn't persistent, so the route cache is cleared on every deploy or
  restart. Station data is rebuilt at every build, so nothing is lost. For a
  cache that survives restarts, or several instances, use Redis (Render Key
  Value) in `CACHES`.
- The free plan has 512 MB of memory. `--preload` loads the app once and
  shares it between the 2 gunicorn workers, which keeps memory within that.

## Project layout

```
config/                      Django settings and root URLs
routing/
  models.py                  Station
  gazetteer.py               Offline city -> coordinates lookup
  stations.py                In-memory KD-tree index and route matching
  optimizer.py               Greedy fuel plan and stop consolidation (pure Python)
  planner.py                 Route geometry -> costed fuel stops
  ors.py                     OpenRouteService client (geocoding and directions, cached)
  services.py                plan_trip(): shared by the API, map page and CLI
  views.py, serializers.py   REST endpoint, map page, /healthz/
  throttles.py               Per-client and global rate limits
  templates/routing/map.html Leaflet map page (Esri street tiles, no API key)
  management/commands/       load_stations, plan_route
  tests/                     Optimizer (incl. brute-force check), planner, ORS client, API
data/                        Fuel price CSV, Census Gazetteer files, geocode overrides
postman_collection.json      Ready-made requests for the demo
render.yaml, build.sh        Render Blueprint and build step
```
