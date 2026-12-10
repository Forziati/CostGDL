"""Lógica de negocio del registro de entradas/salidas (independiente de Streamlit)."""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from core.config import Settings
from core.geo import evaluate_position, is_valid_coordinate
from core.repository import Repository, RepositoryError
from core.security import hash_pin, is_valid_pin_format
from core.timeutil import fmt_local

OUTSIDE_MESSAGE = "Registro rechazado. Te encontrás fuera del área autorizada del proyecto."

GPS_ERROR_MESSAGES = {
    "denied": "No se autorizó el acceso a tu ubicación. Permite la ubicación para este sitio en el "
              "navegador (candado junto a la dirección) y vuelve a intentarlo. No se registró asistencia.",
    "unavailable": "No se pudo determinar tu ubicación. Activa el GPS del teléfono, sal a un lugar "
                   "abierto e inténtalo de nuevo. No se registró asistencia.",
    "timeout": "Tardó demasiado en obtenerse tu ubicación. Activa el GPS, sal a un lugar abierto e "
               "inténtalo de nuevo. No se registró asistencia.",
    "insecure": "El navegador solo permite la ubicación en conexiones seguras (HTTPS). "
                "No se registró asistencia.",
    "unsupported": "Este navegador no permite obtener la ubicación. No se registró asistencia.",
}


@dataclass(frozen=True)
class Outcome:
    ok: bool
    level: str      # "success" | "warning" | "error"
    message: str
    code: str       # código estable para pruebas / auditoría


def _fail(code: str, message: str, level: str = "error") -> Outcome:
    return Outcome(False, level, message, code)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def process_movement(repo: Repository, settings: Settings, payload: Mapping[str, Any],
                     client_key: str) -> Outcome:
    """Valida PIN → bloqueo por intentos → GPS → geocerca → registro atómico.

    `payload`: request_id, action ("in"|"out"), pin, lat, lon, accuracy, error (opcional).
    Nada se guarda como asistencia salvo que todo sea válido.
    """
    try:
        return _process(repo, settings, payload, client_key)
    except RepositoryError:
        return _fail("db_error", "No se pudo comunicar con el servidor. Revisa tu conexión e inténtalo "
                     "de nuevo en unos minutos. Antes de reintentar, verifica que el movimiento no haya "
                     "quedado ya registrado.")


def _process(repo: Repository, settings: Settings, payload: Mapping[str, Any], client_key: str) -> Outcome:
    # 1) Error de GPS reportado por el navegador: no se registra nada.
    gps_error = payload.get("error")
    if gps_error:
        return _fail("gps_error", GPS_ERROR_MESSAGES.get(str(gps_error), GPS_ERROR_MESSAGES["unavailable"]))

    # 2) Estructura de la petición
    try:
        request_id = str(uuid.UUID(str(payload.get("request_id"))))
    except ValueError:
        return _fail("bad_request", "Solicitud inválida. Vuelve a intentarlo.")
    action = payload.get("action")
    if action not in ("in", "out"):
        return _fail("bad_request", "Solicitud inválida. Vuelve a intentarlo.")
    movement = "entrada" if action == "in" else "salida"

    # 3) Limitación de intentos (antes de calcular hashes costosos)
    per_client, global_ = repo.recent_pin_failures(client_key, settings.lockout_minutes)
    if per_client >= settings.max_pin_failures_per_client or global_ >= settings.max_pin_failures_global:
        return _fail("locked", f"Demasiados intentos fallidos. Espera {settings.lockout_minutes} "
                     "minutos e inténtalo de nuevo, o consulta al administrador.", "warning")

    # 4) PIN
    pin = payload.get("pin")
    worker = None
    if is_valid_pin_format(pin):
        worker = repo.find_worker_by_pin_hash(hash_pin(pin, settings.pin_pepper))
    if worker is None:
        repo.log_audit("pin_failed", client_key=client_key, details={"movement": movement})
        return _fail("bad_pin", "PIN incorrecto.")
    if not worker["active"]:
        repo.log_audit("inactive_worker_attempt", worker_id=worker["id"], client_key=client_key,
                       details={"movement": movement})
        return _fail("inactive", "Tu acceso está desactivado. Contacta al administrador.")

    # 5) Proyecto / geocerca
    project = repo.get_project()
    if project is None:
        return _fail("no_project", "El proyecto aún no está configurado. Contacta al administrador.")

    lat, lon, acc = _number(payload.get("lat")), _number(payload.get("lon")), _number(payload.get("accuracy"))
    if lat is None or lon is None or acc is None or not is_valid_coordinate(lat, lon):
        repo.log_audit("invalid_location", worker_id=worker["id"], client_key=client_key,
                       details={"movement": movement})
        return _fail("bad_location", "No se recibió una ubicación válida. Inténtalo de nuevo.")

    geo = evaluate_position(lat, lon, acc, project["latitude"], project["longitude"],
                            project["allowed_radius_m"], project["max_gps_accuracy_m"])
    # Datos de ubicación en auditoría: coordenadas redondeadas (~110 m) para minimizar exposición.
    audit_details = {"movement": movement, "distance_m": round(geo.distance_m),
                     "accuracy_m": round(acc), "lat": round(lat, 3), "lon": round(lon, 3)}

    if geo.status == "low_accuracy":
        repo.log_audit("gps_low_accuracy", worker_id=worker["id"], client_key=client_key,
                       details={**audit_details, "max_accuracy_m": project["max_gps_accuracy_m"]})
        return _fail("low_accuracy",
                     f"Precisión del GPS insuficiente (±{round(acc)} m; se requiere ±{project['max_gps_accuracy_m']} m "
                     "o mejor). Sal a un lugar abierto, espera unos segundos y presiona el botón de nuevo. "
                     "No se registró asistencia.", "warning")
    if geo.status == "outside":
        repo.log_audit("geofence_rejected", worker_id=worker["id"], client_key=client_key,
                       details={**audit_details, "radius_m": project["allowed_radius_m"]})
        return _fail("outside", OUTSIDE_MESSAGE)

    # 6) Registro atómico en la base de datos (bloqueo por trabajador + idempotencia)
    res = repo.register_movement(worker["id"], movement, lat, lon, acc, geo.distance_m, request_id)
    if res.get("ok"):
        when = fmt_local(res["timestamp_utc"], "%H:%M:%S del %d/%m/%Y")
        verb = "Entrada" if movement == "entrada" else "Salida"
        return Outcome(True, "success", f"{verb} registrada a las {when}. {worker['full_name']}.",
                       "duplicate_ok" if res.get("duplicate") else "ok")

    code = res.get("code")
    repo.log_audit("sequence_rejected", worker_id=worker["id"], client_key=client_key,
                   details={"movement": movement, "reason": code})
    if code == "ENTRADA_ABIERTA":
        return _fail("open_entry", "Ya tienes una entrada abierta. Registra primero tu salida.", "warning")
    if code == "SIN_ENTRADA_ABIERTA":
        return _fail("no_open_entry", "No tienes una entrada abierta. Registra primero tu entrada.", "warning")
    if code == "TRABAJADOR_INACTIVO":
        return _fail("inactive", "Tu acceso está desactivado. Contacta al administrador.")
    return _fail("db_rejected", "No se pudo registrar el movimiento. Inténtalo de nuevo.")
