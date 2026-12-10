"""Alta de trabajadores y asignación de PIN (los PIN se muestran una sola vez)."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from core.config import Settings
from core.repository import DuplicatePinError, RepositoryError
from core.security import generate_pin, hash_pin

MAX_BULK_ROWS = 500
MAX_ATTEMPTS = 20


@dataclass(frozen=True)
class NewWorker:
    worker_id: int
    full_name: str
    company: str
    position: str
    pin: str  # solo existe en memoria; en la BD queda únicamente el hash


def clean_text(value: str, max_len: int = 120) -> str:
    return " ".join(str(value).split())[:max_len]


def create_worker_with_pin(repo, settings: Settings, full_name: str, company: str, position: str) -> NewWorker:
    full_name, company, position = clean_text(full_name), clean_text(company), clean_text(position)
    if len(full_name) < 3 or not company or not position:
        raise ValueError("Nombre (mín. 3 caracteres), empresa y puesto son obligatorios.")
    for _ in range(MAX_ATTEMPTS):
        pin = generate_pin()
        try:
            row = repo.create_worker(full_name, company, position, hash_pin(pin, settings.pin_pepper))
        except DuplicatePinError:
            continue  # colisión con el PIN de otro trabajador: generar otro
        return NewWorker(row["id"], full_name, company, position, pin)
    raise RepositoryError("No se pudo generar un PIN único. Inténtalo de nuevo.")


def reset_worker_pin(repo, settings: Settings, worker_id: int) -> str:
    for _ in range(MAX_ATTEMPTS):
        pin = generate_pin()
        try:
            repo.set_worker_pin(worker_id, hash_pin(pin, settings.pin_pepper))
        except DuplicatePinError:
            continue
        return pin
    raise RepositoryError("No se pudo generar un PIN único. Inténtalo de nuevo.")


def parse_bulk_csv(raw: bytes) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Lee un CSV con columnas nombre, empresa, puesto. Devuelve (filas válidas, errores)."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    fields = {(f or "").strip().lower(): f for f in (reader.fieldnames or [])}
    aliases = {"nombre": ("nombre", "nombre completo", "full_name"),
               "empresa": ("empresa", "contratista", "company"),
               "puesto": ("puesto", "categoría", "categoria", "position")}
    cols = {}
    for key, names in aliases.items():
        found = next((fields[n] for n in names if n in fields), None)
        if found is None:
            return [], [f"Falta la columna «{key}». Columnas encontradas: {', '.join(fields) or 'ninguna'}."]
        cols[key] = found
    rows, errors = [], []
    for i, rec in enumerate(reader, start=2):
        name, company, position = (clean_text(rec.get(cols[k]) or "") for k in ("nombre", "empresa", "puesto"))
        if not (name or company or position):
            continue
        if len(name) < 3 or not company or not position:
            errors.append(f"Fila {i}: nombre, empresa y puesto son obligatorios.")
        else:
            rows.append((name, company, position))
    if len(rows) > MAX_BULK_ROWS:
        return [], [f"Máximo {MAX_BULK_ROWS} trabajadores por carga."]
    return rows, errors
