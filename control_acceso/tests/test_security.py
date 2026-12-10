import pytest

from core import security as sec

PEPPER = "p" * 40


def test_pin_hash_is_deterministic_and_not_plaintext():
    h = sec.hash_pin("48291735", PEPPER)
    assert h == sec.hash_pin("48291735", PEPPER)
    assert "48291735" not in h and h.startswith("v1$")


def test_pin_hash_depends_on_pepper_and_pin():
    assert sec.hash_pin("48291735", PEPPER) != sec.hash_pin("48291735", "q" * 40)
    assert sec.hash_pin("48291735", PEPPER) != sec.hash_pin("48291736", PEPPER)


def test_short_pepper_and_bad_pin_rejected():
    with pytest.raises(ValueError):
        sec.hash_pin("48291735", "short")
    with pytest.raises(ValueError):
        sec.hash_pin("abc", PEPPER)


@pytest.mark.parametrize("pin,ok", [("12345678", True), ("123456", True), ("12345", False), ("1234567890123", False),
                                    ("12a45678", False), ("", False), (None, False), (12345678, False)])
def test_pin_format(pin, ok):
    assert sec.is_valid_pin_format(pin) is ok


@pytest.mark.parametrize("pin", ["11111111", "12345678", "87654321", "12121212", "00000000", "23456789"])
def test_weak_pins_detected(pin):
    assert sec.is_weak_pin(pin)


def test_generated_pins_are_valid_strong_and_varied():
    pins = {sec.generate_pin() for _ in range(300)}
    assert len(pins) > 290
    assert all(len(p) == sec.PIN_LENGTH and p.isdigit() and not sec.is_weak_pin(p) for p in pins)


def test_client_fingerprint_stable_and_opaque():
    a = sec.client_fingerprint(PEPPER, "203.0.113.5")
    assert a == sec.client_fingerprint(PEPPER, "203.0.113.5")
    assert a != sec.client_fingerprint(PEPPER, "203.0.113.6")
    assert "203" not in a


def test_password_hash_roundtrip_and_salting():
    h1, h2 = sec.hash_password("Clave-Segura-2024"), sec.hash_password("Clave-Segura-2024")
    assert h1 != h2  # sal aleatoria
    assert sec.verify_password("Clave-Segura-2024", h1)
    assert not sec.verify_password("clave-segura-2024", h1)
    assert not sec.verify_password("x", "formato-invalido")


def test_password_policy():
    assert sec.password_problems("corta1A")
    assert sec.password_problems("todominusculas123456")
    assert not sec.password_problems("Clave-Segura-2024")
