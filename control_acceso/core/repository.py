"""Acceso a datos (Supabase/PostgREST). Todas las consultas son parametrizadas
por el cliente; no se construye SQL con texto del usuario."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Protocol

from core.config import Settings


class RepositoryError(RuntimeError):
    """Fallo de conexión o de base de datos (mensaje apto para mostrar)."""


class DuplicatePinError(RepositoryError):
    """El hash de PIN ya existe (colisión: generar otro)."""


class Repository(Protocol):  # contrato usado por la lógica y por los dobles de prueba
    def get_project(self) -> dict | None: ...
    def find_worker_by_pin_hash(self, pin_hash: str) -> dict | None: ...
    def recent_pin_failures(self, client_key: str, minutes: int) -> tuple[int, int]: ...
    def log_audit(self, event_type: str, *, worker_id: int | None = None,
                  details: dict | None = None, client_key: str | None = None,
                  actor: str | None = None) -> None: ...
    def register_movement(self, worker_id: int, movement: str, lat: float, lon: float,
                          accuracy: float, distance: float, request_id: str) -> dict: ...


def _is_unique_violation(exc: Exception) -> bool:
    return getattr(exc, "code", None) == "23505" or "23505" in str(exc)


class SupabaseRepository:
    def __init__(self, settings: Settings):
        from supabase import create_client  # import perezoso: las pruebas no lo necesitan

        try:
            self.db = create_client(settings.supabase_url, settings.supabase_service_key)
        except Exception as exc:  # clave/URL mal formadas
            raise RepositoryError("No se pudo crear el cliente de Supabase. Revisa los secretos.") from exc

    # ------------------------------------------------------------ helpers
    def _run(self, query):
        try:
            return query.execute().data
        except Exception as exc:
            if _is_unique_violation(exc):
                raise DuplicatePinError("Valor duplicado.") from exc
            raise RepositoryError("No se pudo comunicar con la base de datos.") from exc

    def _rpc(self, name: str, params: dict) -> Any:
        return self._run(self.db.rpc(name, params))

    # ----------------------------------------------------------- proyecto
    def get_project(self) -> dict | None:
        rows = self._run(self.db.table("projects").select("*").eq("active", True).limit(1))
        return rows[0] if rows else None

    def update_project(self, project_id: int, values: dict) -> None:
        values = {**values, "updated_at": datetime.now(timezone.utc).isoformat()}
        self._run(self.db.table("projects").update(values).eq("id", project_id))

    # -------------------------------------------------------- trabajadores
    def find_worker_by_pin_hash(self, pin_hash: str) -> dict | None:
        rows = self._run(self.db.table("workers")
                         .select("id,full_name,company,position,active")
                         .eq("pin_hash", pin_hash).limit(1))
        return rows[0] if rows else None

    def list_workers(self) -> list[dict]:
        return self._run(self.db.table("workers")
                         .select("id,full_name,company,position,active,created_at,pin_updated_at")
                         .order("full_name")) or []

    def create_worker(self, full_name: str, company: str, position: str, pin_hash: str) -> dict:
        rows = self._run(self.db.table("workers").insert({
            "full_name": full_name, "company": company, "position": position, "pin_hash": pin_hash}))
        return rows[0]

    def update_worker(self, worker_id: int, values: dict) -> None:
        allowed = {k: v for k, v in values.items() if k in {"full_name", "company", "position", "active"}}
        self._run(self.db.table("workers").update(allowed).eq("id", worker_id))

    def set_worker_pin(self, worker_id: int, pin_hash: str) -> None:
        self._run(self.db.table("workers").update(
            {"pin_hash": pin_hash, "pin_updated_at": datetime.now(timezone.utc).isoformat()}
        ).eq("id", worker_id))

    # ----------------------------------------------------------- auditoría
    def recent_pin_failures(self, client_key: str, minutes: int) -> tuple[int, int]:
        res = self._rpc("recent_pin_failures", {"p_client_key": client_key, "p_minutes": minutes}) or {}
        return int(res.get("client", 0)), int(res.get("global", 0))

    def log_audit(self, event_type: str, *, worker_id: int | None = None,
                  details: dict | None = None, client_key: str | None = None,
                  actor: str | None = None) -> None:
        try:
            self._run(self.db.table("audit_logs").insert({
                "event_type": event_type, "worker_id": worker_id, "details": details or {},
                "client_key": client_key, "actor": actor}))
        except RepositoryError:
            pass  # la auditoría nunca debe impedir responder al usuario

    def fetch_audit(self, start: datetime, end: datetime, event_types: list[str] | None = None,
                    limit: int = 5000) -> list[dict]:
        q = (self.db.table("audit_logs")
             .select("id,event_type,worker_id,timestamp_utc,details,actor,workers(full_name,company)")
             .gte("timestamp_utc", start.isoformat()).lt("timestamp_utc", end.isoformat())
             .order("timestamp_utc", desc=True))
        if event_types:
            q = q.in_("event_type", event_types)
        return self._paged(q, limit)

    # ---------------------------------------------------------- asistencia
    def register_movement(self, worker_id: int, movement: str, lat: float, lon: float,
                          accuracy: float, distance: float, request_id: str) -> dict:
        return self._rpc("register_movement", {
            "p_worker_id": worker_id, "p_movement": movement, "p_lat": lat, "p_lon": lon,
            "p_accuracy": accuracy, "p_distance": distance, "p_request_id": request_id}) or {}

    def manual_exit(self, worker_id: int, when: datetime, note: str) -> dict:
        return self._rpc("admin_manual_exit", {
            "p_worker_id": worker_id, "p_timestamp": when.isoformat(), "p_note": note}) or {}

    def worker_status(self) -> list[dict]:
        return self._rpc("worker_status", {}) or []

    def daily_counts(self, since: datetime, tz: str) -> list[dict]:
        return self._rpc("daily_counts", {"p_from": since.isoformat(), "p_tz": tz}) or []

    def fetch_attendance(self, start: datetime, end: datetime, worker_ids: list[int] | None = None,
                         movement: str | None = None, limit: int = 20000) -> list[dict]:
        q = (self.db.table("attendance")
             .select("id,worker_id,movement_type,timestamp_utc,latitude,longitude,accuracy_m,"
                     "distance_from_site_m,status,note,workers(full_name,company,position)")
             .gte("timestamp_utc", start.isoformat()).lt("timestamp_utc", end.isoformat())
             .order("timestamp_utc", desc=True).order("id", desc=True))
        if worker_ids is not None:
            if not worker_ids:
                return []
            q = q.in_("worker_id", worker_ids)
        if movement:
            q = q.eq("movement_type", movement)
        return self._paged(q, limit)

    def _paged(self, query, limit: int, page: int = 1000) -> list[dict]:
        out: list[dict] = []
        while len(out) < limit:
            chunk = self._run(query.range(len(out), len(out) + page - 1)) or []
            out.extend(chunk)
            if len(chunk) < page:
                break
        return out[:limit]

    def purge_location_data(self, days: int) -> dict:
        return self._rpc("purge_location_data", {"p_days": days}) or {}

    # --------------------------------------------------------- administradores
    def get_admin(self, username: str) -> dict | None:
        rows = self._run(self.db.table("admins").select("*").eq("username", username).limit(1))
        return rows[0] if rows else None

    def create_admin(self, username: str, password_hash: str) -> None:
        self._run(self.db.table("admins").insert({"username": username, "password_hash": password_hash}))

    def update_admin(self, admin_id: int, values: dict) -> None:
        self._run(self.db.table("admins").update(values).eq("id", admin_id))
