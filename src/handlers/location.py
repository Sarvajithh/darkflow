"""Travel times from Amazon Location (Routes), scooter mode, with a straight-line fallback."""

import json

import boto3

from core.geo import fallback_minutes

geo = boto3.client("geo-routes")


def minutes_matrix(origins: list[tuple[float, float]], destinations: list[tuple[float, float]],
                   fog: float, fallback_speed_kmh: float) -> tuple[list[list[float]], str]:
    """matrix[i][j] = fog-adjusted minutes from origins[i] to destinations[j]. Points are (lat, lon).

    One API call for the whole matrix. Location returns traffic-aware times for "now"; fog is
    applied on top because routing engines don't model visibility.
    """
    try:
        resp = geo.calculate_route_matrix(
            Origins=[{"Position": [lon, lat]} for lat, lon in origins],        # Location wants [lon, lat]
            Destinations=[{"Position": [lon, lat]} for lat, lon in destinations],
            TravelMode="Scooter",
            DepartNow=True,
            RoutingBoundary={"Unbounded": True},
        )
        matrix = []
        for i, row in enumerate(resp["RouteMatrix"]):
            out = []
            for j, cell in enumerate(row):
                if "Duration" in cell and not cell.get("Error"):
                    out.append(cell["Duration"] / 60 * fog)
                else:  # one unroutable pair shouldn't sink the whole matrix
                    out.append(fallback_minutes(*origins[i], *destinations[j], fallback_speed_kmh) * fog)
            matrix.append(out)
        return matrix, "location"
    except Exception as exc:
        print(json.dumps({"location_error": str(exc)}))
        return [[fallback_minutes(*o, *d, fallback_speed_kmh) * fog for d in destinations]
                for o in origins], "fallback"
