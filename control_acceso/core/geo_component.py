"""Puente Python ↔ navegador para la geolocalización.

Python NO accede al GPS: el componente (frontend/index.html) llama a
`navigator.geolocation` en el teléfono del trabajador y devuelve las coordenadas
a Streamlit. El servidor revalida todo (PIN, precisión, geocerca).
"""
from __future__ import annotations

from pathlib import Path

import streamlit.components.v1 as components

_FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
_component = components.declare_component("access_geo_form", path=str(_FRONTEND))


def access_form(*, max_accuracy: float, ack: str | None, reset_token: int, key: str = "access_form"):
    """Dibuja el formulario (PIN + botones + estado GPS). Devuelve el último envío o None."""
    return _component(max_accuracy=float(max_accuracy), ack=ack, reset_token=int(reset_token),
                      key=key, default=None)
