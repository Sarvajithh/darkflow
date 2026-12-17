"""Small geometry helpers. Real travel times come from Amazon Location; these are the fallback."""

import math
import random

EARTH_KM = 6371.0
ROAD_FACTOR = 1.3  # roads are longer than straight lines; a common rule of thumb for cities


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(a))


def fallback_minutes(lat1, lon1, lat2, lon2, speed_kmh: float) -> float:
    return haversine_km(lat1, lon1, lat2, lon2) * ROAD_FACTOR / speed_kmh * 60


def point_near(rng: random.Random, lat: float, lon: float, radius_km: float) -> tuple[float, float]:
    """Uniform random point within radius_km. sqrt() spreads points evenly over the disc
    instead of bunching them at the centre."""
    r = radius_km * math.sqrt(rng.random())
    theta = rng.uniform(0, 2 * math.pi)
    dlat = r * math.cos(theta) / 111.0
    dlon = r * math.sin(theta) / (111.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def corridor(store_lat: float, store_lon: float, lat: float, lon: float) -> str:
    """Which side of the store a drop is on (N/E/S/W). Orders on the same side can share a rider."""
    dy = lat - store_lat
    dx = (lon - store_lon) * math.cos(math.radians(store_lat))
    bearing = (math.degrees(math.atan2(dx, dy)) + 360) % 360  # 0 = north, 90 = east
    return ["N", "E", "S", "W"][int(((bearing + 45) % 360) // 90)]
