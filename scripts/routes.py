"""One-time setup: fetch each hub -> store truck route from Amazon Location and save it.

  python -m scripts.routes

For each store it stores the route's distance and clear-road duration, and adds 5 "route_point"
items (midpoints of 5 equal stretches of the road) to the Stores table. The weather feed and the
fog scenario cover every item in that table, so fog becomes known ALONG the road, not just at
both ends. Re-run after `seed --only stores`, which overwrites the store items.
"""

from decimal import Decimal

import boto3

from scripts.common import db_table

from core.geo import haversine_km  # noqa: E402

SEGMENTS = 5


def sample_points(line: list[list[float]], n: int) -> list[tuple[float, float]]:
    """Midpoints of n equal-length stretches along a [lon, lat] polyline, returned as (lat, lon)."""
    pts = [(lat, lon) for lon, lat in line]
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + haversine_km(*a, *b))
    total, out, j = cum[-1], [], 0
    for i in range(n):
        target = total * (i + 0.5) / n
        while j < len(cum) - 2 and cum[j + 1] < target:
            j += 1
        seg = cum[j + 1] - cum[j] or 1e-9
        f = (target - cum[j]) / seg
        (la1, lo1), (la2, lo2) = pts[j], pts[j + 1]
        out.append((la1 + f * (la2 - la1), lo1 + f * (lo2 - lo1)))
    return out


def main() -> None:
    geo = boto3.client("geo-routes")
    stores_t = db_table("stores")
    items = stores_t.scan()["Items"]
    hub = next(i for i in items if i["kind"] == "hub")
    for store in (i for i in items if i["kind"] == "store"):
        resp = geo.calculate_routes(
            Origin=[float(hub["lon"]), float(hub["lat"])],
            Destination=[float(store["lon"]), float(store["lat"])],
            TravelMode="Truck",
            LegGeometryFormat="Simple",
        )
        route = resp["Routes"][0]
        line = [p for leg in route["Legs"] for p in leg["Geometry"]["LineString"]]
        points = sample_points(line, SEGMENTS)
        sid = store["store_id"]
        ids = []
        with stores_t.batch_writer() as batch:
            for k, (lat, lon) in enumerate(points, start=1):
                pid = f"RP-{sid.replace('DS-', '')}-{k}"
                ids.append(pid)
                batch.put_item(Item={"store_id": pid, "kind": "route_point", "route_of": sid, "seq": k,
                                     "lat": Decimal(str(round(lat, 6))), "lon": Decimal(str(round(lon, 6)))})
        km = route["Summary"]["Distance"] / 1000
        minutes = route["Summary"]["Duration"] / 60
        stores_t.update_item(
            Key={"store_id": sid},
            UpdateExpression="SET route_km = :k, route_base_min = :m, route_points = :p",
            ExpressionAttributeValues={":k": Decimal(str(round(km, 1))), ":m": Decimal(str(round(minutes, 1))),
                                       ":p": ids})
        print(f"  {sid}: {km:.1f} km, {minutes:.0f} min clear road, {len(ids)} route points")
    print("Done. Run the weather fetcher (or fog_scenario on) so the new points get weather.")


if __name__ == "__main__":
    main()
