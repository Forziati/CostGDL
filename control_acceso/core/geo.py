"""Geocerca: distancia de Haversine y reglas de aceptación de una lectura GPS."""
from __future__ import annotations

import math
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_008.8  # radio medio terrestre (IUGG)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distancia en metros sobre la esfera entre dos puntos (grados decimales)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def is_valid_coordinate(lat: object, lon: object) -> bool:
    try:
        la, lo = float(lat), float(lon)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return math.isfinite(la) and math.isfinite(lo) and -90 <= la <= 90 and -180 <= lo <= 180


@dataclass(frozen=True)
class GeofenceResult:
    status: str          # "ok" | "low_accuracy" | "outside"
    distance_m: float
    accuracy_m: float

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def evaluate_position(
    lat: float, lon: float, accuracy_m: float,
    site_lat: float, site_lon: float, radius_m: float, max_accuracy_m: float,
) -> GeofenceResult:
    """Primero se exige precisión suficiente; luego, estar dentro del radio.

    La precisión NO se usa como "beneficio de la duda": solo cuenta el punto
    reportado. Si la precisión es peor que la tolerancia se pide nueva lectura.
    """
    distance = haversine_m(lat, lon, site_lat, site_lon)
    if not math.isfinite(accuracy_m) or accuracy_m < 0 or accuracy_m > max_accuracy_m:
        return GeofenceResult("low_accuracy", distance, accuracy_m)
    if distance > radius_m:
        return GeofenceResult("outside", distance, accuracy_m)
    return GeofenceResult("ok", distance, accuracy_m)
