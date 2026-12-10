"""Autenticación del panel de administración (independiente del PIN de trabajadores)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.config import Settings
from core.security import DUMMY_PASSWORD_HASH, verify_password
from core.timeutil import parse_ts

GENERIC_ERROR = "Usuario o contraseña incorrectos."


def attempt_login(repo, settings: Settings, username: str, password: str) -> tuple[dict | None, str]:
    """Devuelve (admin | None, mensaje de error). Bloquea la cuenta tras demasiados fallos."""
    username = (username or "").strip().lower()
    now = datetime.now(timezone.utc)
    admin = repo.get_admin(username) if username else None

    if admin and admin.get("locked_until") and parse_ts(admin["locked_until"]) > now:
        repo.log_audit("admin_login_failed", actor=username, details={"reason": "locked"})
        return None, f"Cuenta bloqueada temporalmente por intentos fallidos. Intenta en {settings.admin_lockout_minutes} minutos."

    usable = bool(admin and admin["active"])
    # Siempre se calcula un hash (aunque el usuario no exista) para no revelar su existencia por tiempo.
    ok = verify_password(password or "", admin["password_hash"] if usable else DUMMY_PASSWORD_HASH)

    if ok and usable:
        repo.update_admin(admin["id"], {"failed_attempts": 0, "locked_until": None,
                                        "last_login_at": now.isoformat()})
        repo.log_audit("admin_login_ok", actor=username)
        return admin, ""

    if admin:
        failures = int(admin.get("failed_attempts") or 0) + 1
        values: dict = {"failed_attempts": failures}
        if failures >= settings.admin_max_failures:
            values = {"failed_attempts": 0,
                      "locked_until": (now + timedelta(minutes=settings.admin_lockout_minutes)).isoformat()}
        repo.update_admin(admin["id"], values)
    repo.log_audit("admin_login_failed", actor=username[:40], details={"reason": "bad_credentials"})
    return None, GENERIC_ERROR


def session_state_valid(session: dict | None, settings: Settings, now_ts: float) -> bool:
    """Sesión válida: dentro del límite absoluto y sin exceder la inactividad."""
    if not session:
        return False
    if now_ts - session["login_ts"] > settings.admin_session_hours * 3600:
        return False
    if now_ts - session["last_seen_ts"] > settings.admin_idle_minutes * 60:
        return False
    return True
