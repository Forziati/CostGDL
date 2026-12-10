"""Carga de configuración desde st.secrets (o variables de entorno / secrets.toml)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from core.security import MIN_PEPPER_LENGTH


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    supabase_url: str
    supabase_service_key: str
    pin_pepper: str
    max_pin_failures_per_client: int = 5
    max_pin_failures_global: int = 40
    lockout_minutes: int = 15
    admin_max_failures: int = 5
    admin_lockout_minutes: int = 15
    admin_idle_minutes: int = 30
    admin_session_hours: int = 8


def settings_from_mapping(data: Mapping[str, Any]) -> Settings:
    sb = data.get("supabase", {}) or {}
    sec = data.get("security", {}) or {}
    url = str(sb.get("url", "")).strip()
    key = str(sb.get("service_key", "")).strip()
    pepper = str(sec.get("pin_pepper", "")).strip()
    missing = [n for n, v in (("supabase.url", url), ("supabase.service_key", key),
                              ("security.pin_pepper", pepper)) if not v]
    if missing:
        raise ConfigError("Faltan secretos: " + ", ".join(missing))
    if not url.startswith("https://"):
        raise ConfigError("supabase.url debe comenzar con https://")
    if len(pepper) < MIN_PEPPER_LENGTH:
        raise ConfigError(f"security.pin_pepper debe tener al menos {MIN_PEPPER_LENGTH} caracteres.")
    opts = {k: int(sec[k]) for k in (
        "max_pin_failures_per_client", "max_pin_failures_global", "lockout_minutes",
        "admin_max_failures", "admin_lockout_minutes", "admin_idle_minutes", "admin_session_hours",
    ) if k in sec}
    return Settings(url, key, pepper, **opts)


def load_settings_from_file(path: str | Path | None = None) -> Settings:
    """Para scripts de línea de comandos (create_admin.py). Acepta variables de entorno."""
    p = Path(path) if path else Path(__file__).resolve().parent.parent / ".streamlit" / "secrets.toml"
    data: dict[str, Any] = {}
    if p.exists():
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    env = {
        "supabase": {"url": os.getenv("SUPABASE_URL"), "service_key": os.getenv("SUPABASE_SERVICE_KEY")},
        "security": {"pin_pepper": os.getenv("PIN_PEPPER")},
    }
    for section, vals in env.items():
        for k, v in vals.items():
            if v:
                data.setdefault(section, {})[k] = v
    return settings_from_mapping(data)
