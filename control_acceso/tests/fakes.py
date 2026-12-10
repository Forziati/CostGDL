"""Repositorio en memoria que reproduce las reglas del SQL (para probar la lógica sin Supabase)."""
from __future__ import annotations

from datetime import datetime, timezone

from core.config import Settings
from core.repository import DuplicatePinError, RepositoryError
from core.security import hash_pin

PEPPER = "p" * 40
SETTINGS = Settings("https://x.supabase.co", "key", PEPPER)
SITE = {"id": 1, "name": "Obra Norte", "latitude": 19.432608, "longitude": -99.133209,
        "allowed_radius_m": 300, "max_gps_accuracy_m": 50, "location_retention_days": 90, "active": True}


class FakeRepo:
    def __init__(self):
        self.project = dict(SITE)
        self.workers: dict[int, dict] = {}
        self.attendance: list[dict] = []
        self.audit: list[dict] = []
        self.fail_db = False
        self.pin_failures = (0, 0)  # (cliente, global) forzados; None = contar del audit

    def add_worker(self, pin: str, name="Juan Pérez", active=True) -> int:
        wid = len(self.workers) + 1
        h = hash_pin(pin, PEPPER)
        if any(w["pin_hash"] == h for w in self.workers.values()):
            raise DuplicatePinError("dup")
        self.workers[wid] = dict(id=wid, full_name=name, company="ACME", position="Albañil",
                                 active=active, pin_hash=h)
        return wid

    def _check(self):
        if self.fail_db:
            raise RepositoryError("db down")

    def get_project(self):
        self._check(); return self.project

    def find_worker_by_pin_hash(self, h):
        self._check()
        return next((w for w in self.workers.values() if w["pin_hash"] == h), None)

    def recent_pin_failures(self, client_key, minutes):
        self._check()
        ev = [a for a in self.audit if a["event_type"] == "pin_failed"]
        return sum(a["client_key"] == client_key for a in ev), len(ev)

    def log_audit(self, event_type, *, worker_id=None, details=None, client_key=None, actor=None):
        self.audit.append(dict(event_type=event_type, worker_id=worker_id, details=details or {},
                               client_key=client_key, actor=actor))

    def register_movement(self, worker_id, movement, lat, lon, accuracy, distance, request_id):
        self._check()
        dup = next((a for a in self.attendance if a["request_id"] == request_id), None)
        if dup:
            return {"ok": True, "duplicate": True, "timestamp_utc": dup["timestamp_utc"]}
        mine = [a for a in self.attendance if a["worker_id"] == worker_id]
        last = mine[-1]["movement_type"] if mine else None
        if movement == "entrada" and last == "entrada":
            return {"ok": False, "code": "ENTRADA_ABIERTA"}
        if movement == "salida" and last != "entrada":
            return {"ok": False, "code": "SIN_ENTRADA_ABIERTA"}
        row = dict(worker_id=worker_id, movement_type=movement, request_id=request_id,
                   timestamp_utc=datetime.now(timezone.utc).isoformat(), lat=lat, lon=lon,
                   accuracy=accuracy, distance=distance)
        self.attendance.append(row)
        return {"ok": True, "duplicate": False, "timestamp_utc": row["timestamp_utc"]}
