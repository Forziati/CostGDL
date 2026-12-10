import math

import pytest

from core.geo import evaluate_position, haversine_m, is_valid_coordinate

LAT, LON = 19.432608, -99.133209


def test_haversine_zero():
    assert haversine_m(LAT, LON, LAT, LON) == 0


def test_haversine_one_degree_latitude_is_about_111km():
    assert haversine_m(0, 0, 1, 0) == pytest.approx(111_195, rel=1e-3)


def test_haversine_known_distance_cdmx_guadalajara():
    # Zócalo CDMX → Catedral de Guadalajara ≈ 460 km (valor de referencia aproximado)
    d = haversine_m(19.4326, -99.1332, 20.6767, -103.3475)
    assert 455_000 < d < 465_000


def test_haversine_is_symmetric_and_handles_antimeridian():
    assert haversine_m(10, 20, 30, 40) == pytest.approx(haversine_m(30, 40, 10, 20))
    assert haversine_m(0, 179.9, 0, -179.9) == pytest.approx(haversine_m(0, 0, 0, 0.2), rel=1e-6)


def _offset_north(meters):  # 1° lat ≈ 111 195 m
    return LAT + meters / 111_195


def test_inside_geofence():
    r = evaluate_position(_offset_north(100), LON, 10, LAT, LON, 300, 50)
    assert r.ok and r.distance_m == pytest.approx(100, abs=1)


def test_outside_geofence():
    r = evaluate_position(_offset_north(450), LON, 10, LAT, LON, 300, 50)
    assert r.status == "outside"


def test_boundary_is_inclusive():
    r = evaluate_position(_offset_north(299.5), LON, 10, LAT, LON, 300, 50)
    assert r.ok


def test_low_accuracy_takes_priority_even_if_inside():
    r = evaluate_position(LAT, LON, 120, LAT, LON, 300, 50)
    assert r.status == "low_accuracy"


def test_accuracy_exactly_at_limit_is_accepted():
    assert evaluate_position(LAT, LON, 50, LAT, LON, 300, 50).ok


@pytest.mark.parametrize("acc", [float("nan"), -1.0, float("inf")])
def test_invalid_accuracy_values_rejected(acc):
    assert evaluate_position(LAT, LON, acc, LAT, LON, 300, 50).status == "low_accuracy"


@pytest.mark.parametrize("lat,lon,expected", [
    (0, 0, True), (90, 180, True), (-90, -180, True), (91, 0, False), (0, 181, False),
    (math.nan, 0, False), ("x", 0, False), (None, 0, False), (math.inf, 0, False)])
def test_coordinate_validation(lat, lon, expected):
    assert is_valid_coordinate(lat, lon) is expected
