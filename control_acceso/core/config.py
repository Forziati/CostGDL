"""Carga de configuración desde st.secrets (o variables de entorno / secrets.toml)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from core.security import MIN_PEPPER_LENGTH

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "data" / "control_acceso.db")


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    pin_pepper: str
    db_path: str = DEFAULT_DB_PATH
    bootstrap_admin_user: str = ""
    bootstrap_admin_password: str = ""
    max_pin_failures_per_client: int = 5
    max_pin_failures_global: int = 40
    lockout_minutes: int = 15
    admin_max_failures: int = 5
    admin_lockout_minutes: int = 15
    admin_idle_minutes: int = 30
    admin_session_hours: int = 8


def settings_from_mapping(data: Mapping[str, Any]) -> Settings:
    sec = data.get("security", {}) or {}
    pepper = str(sec.get("pin_pepper", "")).strip()
    if not pepper:
        raise ConfigError("Falta el secreto security.pin_pepper.")
    if len(pepper) < MIN_PEPPER_LENGTH:
        raise ConfigError(f"security.pin_pepper debe tener al menos {MIN_PEPPER_LENGTH} caracteres.")
    opts = {k: int(sec[k]) for k in (
        "max_pin_failures_per_client", "max_pin_failures_global", "lockout_minutes",
        "admin_max_failures", "admin_lockout_minutes", "admin_idle_minutes", "admin_session_hours",
    ) if k in sec}
    db_path = str((data.get("database", {}) or {}).get("path", "")).strip() or DEFAULT_DB_PATH
    admin = data.get("admin", {}) or {}
    return Settings(pepper, db_path, str(admin.get("username", "")).strip().lower(),
                    str(admin.get("password", "")), **opts)


def load_settings_from_file(path: str | Path | None = None) -> Settings:
    """Para scripts de línea de comandos (create_admin.py). Acepta variables de entorno."""
    p = Path(path) if path else Path(__file__).resolve().parent.parent / ".streamlit" / "secrets.toml"
    data: dict[str, Any] = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    if os.getenv("PIN_PEPPER"):
        data.setdefault("security", {})["pin_pepper"] = os.environ["PIN_PEPPER"]
    if os.getenv("DB_PATH"):
        data.setdefault("database", {})["path"] = os.environ["DB_PATH"]
    return settings_from_mapping(data)
