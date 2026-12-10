import io

import pandas as pd
import pytest

from core.exports import audit_dataframe, history_dataframe, safe_cell, to_csv_bytes, to_xlsx_bytes
from core.repository import DuplicatePinError
from core.security import hash_pin, is_valid_pin_format
from core.timeutil import LOCAL_TZ, local_day_bounds_utc, to_local
from core.workers import create_worker_with_pin, parse_bulk_csv, reset_worker_pin
from tests.fakes import PEPPER, SETTINGS, FakeRepo
from datetime import date


class RepoWithCreate(FakeRepo):
    collisions = 0

    def create_worker(self, name, company, position, pin_hash):
        if self.collisions:
            self.collisions -= 1
            raise DuplicatePinError("dup")
        wid = len(self.workers) + 1
        self.workers[wid] = dict(id=wid, full_name=name, company=company, position=position, active=True, pin_hash=pin_hash)
        return self.workers[wid]

    def set_worker_pin(self, wid, pin_hash):
        if self.collisions:
            self.collisions -= 1
            raise DuplicatePinError("dup")
        self.workers[wid]["pin_hash"] = pin_hash


def test_create_worker_stores_only_hash():
    repo = RepoWithCreate()
    nw = create_worker_with_pin(repo, SETTINGS, "  Ana   López ", "ACME", "Electricista")
    assert nw.full_name == "Ana López" and is_valid_pin_format(nw.pin)
    stored = repo.workers[nw.worker_id]
    assert stored["pin_hash"] == hash_pin(nw.pin, PEPPER) and nw.pin not in str(stored)


def test_pin_collision_retries_with_new_pin():
    repo = RepoWithCreate(); repo.collisions = 3
    assert create_worker_with_pin(repo, SETTINGS, "Ana López", "A", "B").pin


def test_reset_pin_invalidates_old():
    repo = RepoWithCreate()
    nw = create_worker_with_pin(repo, SETTINGS, "Ana López", "A", "B")
    new = reset_worker_pin(repo, SETTINGS, nw.worker_id)
    assert new != nw.pin and repo.workers[nw.worker_id]["pin_hash"] == hash_pin(new, PEPPER)


@pytest.mark.parametrize("name,company,pos", [("ab", "A", "B"), ("Ana López", "", "B"), ("Ana López", "A", "  ")])
def test_create_worker_validation(name, company, pos):
    with pytest.raises(ValueError):
        create_worker_with_pin(RepoWithCreate(), SETTINGS, name, company, pos)


def test_bulk_csv_parsing_semicolon_and_errors():
    raw = "Nombre;Empresa;Puesto\nAna López;ACME;Electricista\n;;\nX;ACME;Y\n".encode("utf-8-sig")
    rows, errors = parse_bulk_csv(raw)
    assert rows == [("Ana López", "ACME", "Electricista")] and len(errors) == 1


def test_bulk_csv_missing_column():
    rows, errors = parse_bulk_csv(b"nombre,empresa\nAna,ACME\n")
    assert not rows and "puesto" in errors[0]


def test_csv_formula_injection_is_neutralized():
    assert safe_cell("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")" and safe_cell("Juan") == "Juan"
    df = pd.DataFrame({"Trabajador": ["=cmd|' /C calc'!A0"]})
    assert b"'=cmd" in to_csv_bytes(df)


ROW = {"worker_id": 1, "movement_type": "entrada", "timestamp_utc": "2026-12-11T05:30:00+00:00",
       "latitude": 19.43261, "longitude": -99.13321, "accuracy_m": 12.0, "distance_from_site_m": 85.0,
       "status": "valid", "workers": {"full_name": "Juan Pérez", "company": "ACME", "position": "Albañil"}}


def test_history_converts_utc_to_mexico_city():
    df = history_dataframe([ROW])
    assert df.loc[0, "Hora"] == "23:30:00" and str(df.loc[0, "Fecha"]) == "2026-12-10"  # UTC-6 en diciembre
    assert "±12 m" in df.loc[0, "Ubicación"] and df.loc[0, "Estado"] == "Válido"


def test_history_handles_purged_coordinates():
    assert history_dataframe([{**ROW, "latitude": None, "longitude": None}]).loc[0, "Ubicación"] == "—"


def test_excel_and_csv_roundtrip():
    df = history_dataframe([ROW])
    back = pd.read_excel(io.BytesIO(to_xlsx_bytes(df)))
    assert back.loc[0, "Trabajador"] == "Juan Pérez"
    assert "Juan Pérez" in to_csv_bytes(df).decode("utf-8-sig")


def test_audit_dataframe_labels():
    a = audit_dataframe([{"event_type": "geofence_rejected", "timestamp_utc": ROW["timestamp_utc"],
                          "details": {"distance_m": 900}, "workers": {"full_name": "Juan", "company": "ACME"}}])
    assert a.loc[0, "Evento"] == "Fuera de la geocerca" and "distance_m=900" in a.loc[0, "Detalle"]


def test_local_day_bounds_are_24h_and_utc_offset():
    s, e = local_day_bounds_utc(date(2026, 12, 10))
    assert (e - s).total_seconds() == 86400 and s.hour == 6
    assert to_local(s).hour == 0 and to_local(s).tzinfo.key == LOCAL_TZ.key
