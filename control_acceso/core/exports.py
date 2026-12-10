"""Construcción de tablas legibles y exportación a CSV / Excel."""
from __future__ import annotations

import io

import pandas as pd

from core.timeutil import to_local

AUDIT_LABELS = {
    "geofence_rejected": "Fuera de la geocerca",
    "gps_low_accuracy": "Precisión GPS insuficiente",
    "pin_failed": "PIN incorrecto",
    "inactive_worker_attempt": "Trabajador inactivo",
    "sequence_rejected": "Secuencia entrada/salida inválida",
    "invalid_location": "Ubicación inválida",
    "admin_login_ok": "Admin: inicio de sesión",
    "admin_login_failed": "Admin: inicio fallido",
    "admin_logout": "Admin: cierre de sesión",
    "worker_created": "Trabajador creado",
    "worker_updated": "Trabajador editado",
    "pin_reset": "PIN restablecido",
    "project_updated": "Configuración editada",
    "manual_exit": "Salida manual",
    "location_purge": "Purga de coordenadas",
    "backup_restored": "Copia de seguridad restaurada",
}

STATUS_LABELS = {"valid": "Válido", "manual": "Cierre manual (admin)"}

HISTORY_COLUMNS = ["Fecha", "Trabajador", "Empresa", "Puesto", "Movimiento", "Hora", "Ubicación", "Estado"]


def safe_cell(value):
    """Evita inyección de fórmulas al abrir en Excel (=, +, -, @ al inicio)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _location_text(r: dict) -> str:
    if r.get("latitude") is None or r.get("longitude") is None:
        return "—"
    parts = [f"{r['latitude']:.5f}, {r['longitude']:.5f}"]
    if r.get("accuracy_m") is not None:
        parts.append(f"±{r['accuracy_m']:.0f} m")
    if r.get("distance_from_site_m") is not None:
        parts.append(f"{r['distance_from_site_m']:.0f} m del centro")
    return " · ".join(parts)


def history_dataframe(rows: list[dict]) -> pd.DataFrame:
    records = []
    for r in rows:
        w = r.get("workers") or {}
        local = to_local(r["timestamp_utc"])
        records.append({
            "Fecha": local.date(),
            "Trabajador": w.get("full_name", f"#{r['worker_id']}"),
            "Empresa": w.get("company", ""),
            "Puesto": w.get("position", ""),
            "Movimiento": r["movement_type"].capitalize(),
            "Hora": local.strftime("%H:%M:%S"),
            "Ubicación": _location_text(r),
            "Estado": STATUS_LABELS.get(r["status"], r["status"]),
        })
    return pd.DataFrame(records, columns=HISTORY_COLUMNS)


def audit_dataframe(rows: list[dict]) -> pd.DataFrame:
    records = []
    for r in rows:
        w = r.get("workers") or {}
        d = r.get("details") or {}
        extra = ", ".join(f"{k}={v}" for k, v in d.items())
        records.append({
            "Fecha y hora": to_local(r["timestamp_utc"]).strftime("%d/%m/%Y %H:%M:%S"),
            "Evento": AUDIT_LABELS.get(r["event_type"], r["event_type"]),
            "Trabajador": w.get("full_name", ""),
            "Empresa": w.get("company", ""),
            "Administrador": r.get("actor") or "",
            "Detalle": extra,
        })
    return pd.DataFrame(records, columns=["Fecha y hora", "Evento", "Trabajador", "Empresa",
                                          "Administrador", "Detalle"])


def _sanitized(df: pd.DataFrame) -> pd.DataFrame:
    text_like = pd.api.types.is_object_dtype
    is_str = pd.api.types.is_string_dtype
    return df.apply(lambda col: col.map(safe_cell) if (text_like(col) or is_str(col)) else col)


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    return _sanitized(df).to_csv(index=False).encode("utf-8-sig")  # BOM: Excel lee bien los acentos


def to_xlsx_bytes(df: pd.DataFrame, sheet_name: str = "Asistencia") -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        _sanitized(df).to_excel(writer, index=False, sheet_name=sheet_name)
        ws = writer.sheets[sheet_name]
        for idx, col in enumerate(df.columns, start=1):
            width = max([len(str(col))] + [len(str(v)) for v in df[col].head(500)]) + 2
            ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = min(width, 60)
        ws.freeze_panes = "A2"
    return buf.getvalue()
