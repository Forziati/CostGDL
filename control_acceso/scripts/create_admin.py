"""Crea (o restablece la contraseña de) un administrador.

Uso (desde la carpeta del proyecto, con .streamlit/secrets.toml configurado).
Solo hace falta si NO usas la sección [admin] de los secretos:
    python scripts/create_admin.py <usuario>
    python scripts/create_admin.py <usuario> --reset      # cambia la contraseña de uno existente

La contraseña se pide de forma interactiva (no queda en el historial de la terminal).
"""
from __future__ import annotations

import argparse
import getpass
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ConfigError, load_settings_from_file  # noqa: E402
from core.repository import RepositoryError  # noqa: E402
from core.sqlite_repository import SqliteRepository  # noqa: E402
from core.security import hash_password, password_problems  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("username", help="3-40 caracteres: a-z, 0-9, punto, guion o guion bajo")
    ap.add_argument("--reset", action="store_true", help="cambiar la contraseña de un administrador existente")
    args = ap.parse_args()

    username = args.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,40}", username):
        print("Usuario inválido (usa 3-40 caracteres: a-z, 0-9, . _ -).")
        return 2
    try:
        repo = SqliteRepository(load_settings_from_file().db_path)
    except (ConfigError, RepositoryError) as exc:
        print(f"Error: {exc}")
        return 2

    password = getpass.getpass("Contraseña (mín. 12 caracteres): ")
    if password != getpass.getpass("Repite la contraseña: "):
        print("Las contraseñas no coinciden.")
        return 2
    problems = password_problems(password)
    if problems:
        print("Contraseña débil: " + " ".join(problems))
        return 2

    try:
        existing = repo.get_admin(username)
        if existing and not args.reset:
            print(f"El usuario «{username}» ya existe. Usa --reset para cambiar su contraseña.")
            return 1
        if existing:
            repo.update_admin(existing["id"], {"password_hash": hash_password(password),
                                               "failed_attempts": 0, "locked_until": None, "active": True})
            print(f"Contraseña de «{username}» actualizada.")
        else:
            repo.create_admin(username, hash_password(password))
            print(f"Administrador «{username}» creado. Entra en /admin de tu app.")
    except RepositoryError as exc:
        print(f"Error de base de datos: {exc} ")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
