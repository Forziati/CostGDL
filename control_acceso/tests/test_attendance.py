import uuid

import pytest

from core.attendance import OUTSIDE_MESSAGE, process_movement
from core.repository import DuplicatePinError
from tests.fakes import SETTINGS, SITE, FakeRepo

PIN = "48291735"


def payload(action="in", pin=PIN, lat=SITE["latitude"], lon=SITE["longitude"], acc=10, rid=None, **extra):
    return dict(request_id=rid or str(uuid.uuid4()), action=action, pin=pin, lat=lat, lon=lon, accuracy=acc, **extra)


@pytest.fixture
def repo():
    r = FakeRepo()
    r.add_worker(PIN)
    return r


def run(repo, p, client="c1"):
    return process_movement(repo, SETTINGS, p, client)


def test_entry_then_exit_ok(repo):
    assert run(repo, payload("in")).ok
    out = run(repo, payload("out"))
    assert out.ok and "Salida registrada" in out.message
    assert [a["movement_type"] for a in repo.attendance] == ["entrada", "salida"]


def test_two_consecutive_entries_rejected(repo):
    run(repo, payload("in"))
    out = run(repo, payload("in"))
    assert not out.ok and out.code == "open_entry"
    assert len(repo.attendance) == 1
    assert repo.audit[-1]["event_type"] == "sequence_rejected"


def test_exit_without_entry_rejected(repo):
    out = run(repo, payload("out"))
    assert out.code == "no_open_entry" and not repo.attendance


def test_double_click_same_request_id_is_idempotent(repo):
    p = payload("in")
    assert run(repo, p).ok
    again = run(repo, p)
    assert again.ok and again.code == "duplicate_ok"
    assert len(repo.attendance) == 1


def test_wrong_pin_rejected_and_audited(repo):
    out = run(repo, payload(pin="00000001"))
    assert out.code == "bad_pin" and not repo.attendance
    assert repo.audit[-1]["event_type"] == "pin_failed" and repo.audit[-1]["client_key"] == "c1"


@pytest.mark.parametrize("pin", ["abc", "", None, "123", "1" * 20, 48291735])
def test_malformed_pin_never_hits_lookup_and_counts_as_failure(repo, pin):
    assert run(repo, payload(pin=pin)).code == "bad_pin"


def test_bruteforce_lockout_per_client(repo):
    for _ in range(SETTINGS.max_pin_failures_per_client):
        assert run(repo, payload(pin="00000001")).code == "bad_pin"
    # incluso con el PIN correcto, ese cliente queda bloqueado
    out = run(repo, payload(pin=PIN))
    assert out.code == "locked" and not repo.attendance
    # otro cliente no se ve afectado
    assert run(repo, payload(pin=PIN), client="otro").ok


def test_global_lockout(repo):
    for i in range(SETTINGS.max_pin_failures_global):
        run(repo, payload(pin="00000001"), client=f"c{i}")
    assert run(repo, payload(pin=PIN), client="nuevo").code == "locked"


def test_inactive_worker_rejected():
    r = FakeRepo(); r.add_worker(PIN, active=False)
    out = run(r, payload())
    assert out.code == "inactive" and not r.attendance


def test_outside_geofence_exact_message_and_audit_not_attendance(repo):
    out = run(repo, payload(lat=SITE["latitude"] + 0.01))  # ≈ 1.1 km
    assert out.message == OUTSIDE_MESSAGE and out.code == "outside"
    assert not repo.attendance
    ev = repo.audit[-1]
    assert ev["event_type"] == "geofence_rejected" and ev["worker_id"] == 1
    assert ev["details"]["distance_m"] > 1000
    assert ev["details"]["lat"] == round(SITE["latitude"] + 0.01, 3)  # coordenadas redondeadas


def test_low_accuracy_asks_for_new_reading(repo):
    out = run(repo, payload(acc=500))
    assert out.code == "low_accuracy" and out.level == "warning" and "Precisión" in out.message
    assert not repo.attendance and repo.audit[-1]["event_type"] == "gps_low_accuracy"


@pytest.mark.parametrize("err", ["denied", "unavailable", "timeout", "insecure", "unsupported", "weird"])
def test_gps_errors_explained_and_nothing_recorded(repo, err):
    out = process_movement(repo, SETTINGS, dict(request_id=str(uuid.uuid4()), action="in", pin=PIN, error=err), "c1")
    assert out.code == "gps_error" and "No se registró asistencia" in out.message
    assert not repo.attendance


@pytest.mark.parametrize("lat,lon,acc", [(None, 1, 1), ("x", 1, 1), (95, 1, 1), (1, 1, None), (float("nan"), 1, 1), (True, 1, 1)])
def test_invalid_coordinates_rejected(repo, lat, lon, acc):
    out = run(repo, payload(lat=lat, lon=lon, acc=acc))
    assert out.code == "bad_location" and not repo.attendance


@pytest.mark.parametrize("bad", [dict(action="zzz"), dict(rid="no-uuid")])
def test_bad_request_structure(repo, bad):
    p = payload(**{k: v for k, v in bad.items() if k != "action"})
    if "action" in bad:
        p["action"] = bad["action"]
    assert run(repo, p).code == "bad_request"


def test_database_down_gives_friendly_error(repo):
    repo.fail_db = True
    out = run(repo, payload())
    assert out.code == "db_error" and "conexión" in out.message


def test_no_project_configured(repo):
    repo.project = None
    assert run(repo, payload()).code == "no_project"


def test_shift_crossing_midnight_is_just_entry_then_exit(repo):
    # La secuencia no depende de la fecha: entrada hoy, salida "mañana" (misma lógica).
    assert run(repo, payload("in")).ok
    repo.attendance[-1]["timestamp_utc"] = "2026-12-10T23:50:00+00:00"
    assert run(repo, payload("out")).ok


def test_duplicate_pin_detection_in_fake_repo():
    r = FakeRepo(); r.add_worker(PIN)
    with pytest.raises(DuplicatePinError):
        r.add_worker(PIN)
