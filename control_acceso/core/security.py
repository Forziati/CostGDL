"""PIN de trabajadores y contraseñas de administrador.

PIN (identifica al trabajador, por eso el hash debe ser determinista):
    PBKDF2-HMAC-SHA256, 200 000 iteraciones, con un *pepper* secreto del
    servidor como sal. Sin el pepper (que NO está en la base de datos) un
    volcado de la BD no permite probar PIN offline.

Contraseña de administrador (se identifica por usuario, así que sí lleva sal propia):
    scrypt (n=2^14, r=8, p=1) con sal aleatoria por usuario.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

PIN_LENGTH = 8
PIN_ITERATIONS = 200_000
MIN_PEPPER_LENGTH = 32
MIN_PASSWORD_LENGTH = 12

_PIN_RE = re.compile(r"^\d{6,12}$")


# ----------------------------------------------------------------- PIN ---
def is_valid_pin_format(pin: object) -> bool:
    return isinstance(pin, str) and bool(_PIN_RE.fullmatch(pin))


def hash_pin(pin: str, pepper: str) -> str:
    if len(pepper) < MIN_PEPPER_LENGTH:
        raise ValueError(f"El pin_pepper debe tener al menos {MIN_PEPPER_LENGTH} caracteres.")
    if not is_valid_pin_format(pin):
        raise ValueError("Formato de PIN inválido.")
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), pepper.encode(), PIN_ITERATIONS)
    return "v1$" + digest.hex()


def is_weak_pin(pin: str) -> bool:
    """Rechaza PIN triviales: pocos dígitos distintos o secuencias."""
    if len(set(pin)) <= 3:
        return True
    diffs = {(int(b) - int(a)) % 10 for a, b in zip(pin, pin[1:])}
    return diffs <= {1} or diffs <= {9}  # ascendente o descendente (con vuelta 9→0)


def generate_pin(length: int = PIN_LENGTH) -> str:
    """PIN numérico aleatorio criptográficamente seguro y no trivial."""
    while True:
        pin = "".join(secrets.choice("0123456789") for _ in range(length))
        if not is_weak_pin(pin):
            return pin


def client_fingerprint(pepper: str, raw_identifier: str) -> str:
    """Huella no reversible del cliente (IP o sesión) para limitar intentos."""
    mac = hmac.new(pepper.encode(), b"client:" + raw_identifier.encode(), hashlib.sha256)
    return mac.hexdigest()[:24]


# ------------------------------------------------------ Admin password ---
def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def hash_password(password: str, *, n: int = 2**14, r: int = 8, p: int = 1) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(hash_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=int(n), r=int(r), p=int(p),
                            dklen=len(expected), maxmem=64 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


# Hash de relleno para igualar el tiempo cuando el usuario no existe.
DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing")


def password_problems(password: str) -> list[str]:
    problems = []
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"Debe tener al menos {MIN_PASSWORD_LENGTH} caracteres.")
    if password.lower() == password or password.upper() == password:
        problems.append("Combina mayúsculas y minúsculas.")
    if not re.search(r"\d", password):
        problems.append("Incluye al menos un número.")
    return problems
