import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from core.attendance import process_movement
from core.config import settings_from_mapping, ConfigError
from core.repository import DuplicatePinError, RepositoryError
from core.security import hash_pin
from core.sqlite_repository import SqliteRepository
from core.workers import create_worker_with_pin
from tests.fakes import PEPPER, SETTINGS, SITE

NOW = lambda: datetime.now(timezone.utc)


@pytest.fixture
def repo(tmp_path):
    return SqliteRepository(tmp_path / "t.db")


@pytest.fixture
def worker(repo):
    return repo.create_worker("Juan Pérez", "ACME", "Albañil", hash_pin("48291735", PEPPER))["id"]


def mv(repo, wid, kind, rid=None):
    return repo.register_movement(wid, kind, 19.4, -99.1, 10.0, 20.0, rid or str(uuid.uuid4()))


def test_schema_is_idempotent_and_project_seeded(tmp_path):
    SqliteRepository(tmp_path / "a.db"); r = SqliteRepository(tmp_path / "a.db")
    assert r.get_project()["allowed_radius_m"] == 300


def test_sequence_rules(repo, worker):
    assert mv(repo, worker, "salida")["code"] == "SIN_ENTRADA_ABIERTA"
    assert mv(repo, worker, "entrada")["ok"]
    assert mv(repo, worker, "entrada")["code"] == "ENTRADA_ABIERTA"
    assert mv(repo, worker, "salida")["ok"]
    assert mv(repo, worker, "salida")["code"] == "SIN_ENTRADA_ABIERTA"


def test_idempotent_request_id(repo, worker):
    rid = str(uuid.uuid4())
    a, b = mv(repo, worker, "entrada", rid), mv(repo, worker, "entrada", rid)
    assert a["ok"] and b["duplicate"] and a["id"] == b["id"]
    assert len(repo.fetch_attendance(NOW() - timedelta(days=1), NOW() + timedelta(days=1))) == 1


def test_inactive_worker_cannot_register(repo, worker):
    repo.update_worker(worker, {"active": False})
    assert mv(repo, worker, "entrada")["code"] == "TRABAJADOR_INACTIVO"


def test_concurrent_entries_only_one_wins(repo, worker):
    results, barrier = [], threading.Barrier(12)

    def go():
        barrier.wait(); results.append(mv(repo, worker, "entrada"))
    ts = [threading.Thread(target=go) for _ in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sum(r["ok"] for r in results) == 1
    assert sum(r.get("code") == "ENTRADA_ABIERTA" for r in results) == 11


def test_duplicate_pin_hash_rejected(repo, worker):
    with pytest.raises(DuplicatePinError):
        repo.create_worker("Otra Persona", "X", "Y", hash_pin("48291735", PEPPER))


def test_attendance_is_immutable_but_coordinates_can_be_purged(repo, worker):
    mv(repo, worker, "entrada")
    with sqlite3.connect(repo.path) as con:
        for sql in ("delete from attendance", "update attendance set movement_type='salida'",
                    "update attendance set timestamp_utc='2000-01-01'"):
            with pytest.raises(sqlite3.DatabaseError, match="ATTENDANCE_IMMUTABLE"):
                con.execute(sql)
        con.execute("update attendance set timestamp_utc = timestamp_utc where 0")  # no-op permitido


def test_manual_exit_rules_and_status(repo, worker):
    start = NOW() - timedelta(hours=10)
    assert repo.manual_exit(worker, NOW(), "x")["code"] == "SIN_ENTRADA_ABIERTA"
    mv(repo, worker, "entrada")
    assert repo.manual_exit(worker, NOW() + timedelta(hours=1), "x")["code"] == "HORA_FUTURA"
    assert repo.manual_exit(worker, start, "x")["code"] == "HORA_ANTERIOR_AL_ULTIMO_MOVIMIENTO"
    assert repo.worker_status()[0]["last_movement"] == "entrada"
    assert repo.manual_exit(worker, NOW(), "olvidó")["ok"]
    st = repo.worker_status()[0]
    assert st["last_movement"] == "salida" and st["active"] is True


def test_fetch_filters_and_embedded_worker(repo, worker):
    other = repo.create_worker("Ana Ruiz", "Otra SA", "Electricista", hash_pin("73140285", PEPPER))["id"]
    mv(repo, worker, "entrada"); mv(repo, other, "entrada"); mv(repo, other, "salida")
    a, b = NOW() - timedelta(hours=1), NOW() + timedelta(hours=1)
    assert len(repo.fetch_attendance(a, b)) == 3
    assert len(repo.fetch_attendance(a, b, [other], "salida")) == 1
    assert repo.fetch_attendance(a, b, []) == []
    row = repo.fetch_attendance(a, b, [worker])[0]
    assert row["workers"] == {"full_name": "Juan Pérez", "company": "ACME", "position": "Albañil"}


def test_daily_counts_local_date(repo, worker):
    mv(repo, worker, "entrada")
    rows = repo.daily_counts(NOW() - timedelta(days=2), "America/Mexico_City")
    assert rows == [{"day": rows[0]["day"], "movement_type": "entrada", "total": 1}]


def test_audit_roundtrip_and_pin_failure_counts(repo, worker):
    for _ in range(3):
        repo.log_audit("pin_failed", client_key="k1")
    repo.log_audit("pin_failed", client_key="k2")
    repo.log_audit("geofence_rejected", worker_id=worker, details={"distance_m": 900, "lat": 19.432})
    assert repo.recent_pin_failures("k1", 15) == (3, 4)
    ev = repo.fetch_audit(NOW() - timedelta(hours=1), NOW() + timedelta(hours=1), ["geofence_rejected"])
    assert ev[0]["details"]["distance_m"] == 900 and ev[0]["workers"]["full_name"] == "Juan Pérez"


def test_purge_removes_old_coordinates_only(repo, worker):
    mv(repo, worker, "entrada")
    with sqlite3.connect(repo.path) as con:  # envejecer sin pasar por la app (solo prueba)
        con.execute("drop trigger attendance_no_edit")
        con.execute("update attendance set timestamp_utc = '2020-01-01T00:00:00.000000+00:00'")
    repo.log_audit("geofence_rejected", details={"lat": 19.4, "lon": -99.1, "distance_m": 5})
    with sqlite3.connect(repo.path) as con:
        con.execute("update audit_logs set timestamp_utc = '2020-01-01T00:00:00.000000+00:00'")
    res = repo.purge_location_data(30)
    assert res["attendance_rows"] == 1 and res["audit_rows"] == 1
    row = repo.fetch_attendance(datetime(2019, 1, 1, tzinfo=timezone.utc), NOW())[0]
    assert row["latitude"] is None and row["movement_type"] == "entrada"


def test_admin_crud_and_booleans(repo):
    repo.create_admin("admin", "hash")
    a = repo.get_admin("admin")
    assert a["active"] is True and repo.count_admins() == 1 and repo.get_admin("nadie") is None
    repo.update_admin(a["id"], {"failed_attempts": 2, "locked_until": "2030-01-01T00:00:00+00:00"})
    assert repo.get_admin("admin")["failed_attempts"] == 2


def test_backup_and_restore_roundtrip(repo, worker, tmp_path):
    mv(repo, worker, "entrada")
    data = repo.export_backup()
    other = SqliteRepository(tmp_path / "otra.db")
    assert other.list_workers() == []
    other.restore_backup(data)
    assert other.list_workers()[0]["full_name"] == "Juan Pérez"
    assert other.worker_status()[0]["last_movement"] == "entrada"
    with pytest.raises(RepositoryError):
        other.restore_backup(b"esto no es sqlite")


def test_full_flow_through_business_logic(repo):
    nw = create_worker_with_pin(repo, SETTINGS, "Ana López", "ACME", "Electricista")
    repo.update_project(1, {"latitude": SITE["latitude"], "longitude": SITE["longitude"]})
    p = lambda action, **kw: dict(request_id=str(uuid.uuid4()), action=action, pin=nw.pin,
                                  lat=SITE["latitude"], lon=SITE["longitude"], accuracy=10, **kw)
    assert process_movement(repo, SETTINGS, p("in"), "c").ok
    assert process_movement(repo, SETTINGS, p("in"), "c").code == "open_entry"
    far = dict(p("out"), lat=SITE["latitude"] + 0.05)
    assert process_movement(repo, SETTINGS, far, "c").code == "outside"
    assert process_movement(repo, SETTINGS, p("out"), "c").ok
    assert process_movement(repo, SETTINGS, dict(p("in"), pin="00000001"), "c").code == "bad_pin"


def test_unwritable_path_gives_friendly_error(tmp_path):
    blocker = tmp_path / "archivo"; blocker.write_text("x")
    with pytest.raises(RepositoryError):
        SqliteRepository(blocker / "sub" / "x.db")


def test_settings_only_need_the_pepper():
    s = settings_from_mapping({"security": {"pin_pepper": "p" * 40}, "admin": {"username": "Admin", "password": "x"}})
    assert s.bootstrap_admin_user == "admin" and s.db_path.endswith("control_acceso.db")
    for bad in ({}, {"security": {"pin_pepper": "corto"}}):
        with pytest.raises(ConfigError):
            settings_from_mapping(bad)
