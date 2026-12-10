"""Excepciones y contrato del repositorio de datos.

La implementación real es core/sqlite_repository.py; las pruebas usan un doble en memoria.
"""
from __future__ import annotations

from typing import Protocol


class RepositoryError(RuntimeError):
    """Fallo de base de datos (mensaje apto para mostrar)."""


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
