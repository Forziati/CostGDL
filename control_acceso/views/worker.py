"""Pantalla del trabajador: solo PIN, entrada/salida y estado del GPS."""
from __future__ import annotations

import html
import time
import uuid

import streamlit as st

from core import services
from core.attendance import Outcome, process_movement
from core.geo_component import access_form
from core.security import client_fingerprint

SESSION_MAX_BAD_PINS = 5
SESSION_LOCK_SECONDS = 300


def page() -> None:
    settings, repo = services.load_or_stop()
    ss = st.session_state
    ss.setdefault("processed", [])      # request_id ya atendidos (evita reprocesar al rerun)
    ss.setdefault("ack", None)
    ss.setdefault("reset_token", 0)
    ss.setdefault("last_outcome", None)
    ss.setdefault("bad_pins", 0)
    ss.setdefault("locked_until", 0.0)
    ss.setdefault("session_id", uuid.uuid4().hex)   # respaldo si el proxy no entrega la IP

    try:
        project = repo.get_project()
    except Exception:
        project = None
    name = html.escape(project["name"]) if project else "— sin configurar —"

    st.markdown('<div class="acc-title">CONTROL DE ACCESO</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="acc-project">Proyecto: <b>{name}</b></div>', unsafe_allow_html=True)

    submission = access_form(
        max_accuracy=project["max_gps_accuracy_m"] if project else 50,
        ack=ss["ack"], reset_token=ss["reset_token"])

    if isinstance(submission, dict):
        rid = str(submission.get("request_id", ""))
        if rid and rid not in ss["processed"]:
            if time.time() < ss["locked_until"]:
                outcome = Outcome(False, "warning", "Demasiados PIN incorrectos en esta sesión. "
                                  "Espera unos minutos e inténtalo de nuevo.", "locked")
            else:
                key = client_fingerprint(settings.pin_pepper, services.client_ip() or ss["session_id"])
                with st.spinner("Validando…"):
                    outcome = process_movement(repo, settings, submission, key)
                if outcome.code == "bad_pin":
                    ss["bad_pins"] += 1
                    if ss["bad_pins"] >= SESSION_MAX_BAD_PINS:
                        ss["locked_until"] = time.time() + SESSION_LOCK_SECONDS
                        ss["bad_pins"] = 0
                elif outcome.ok:
                    ss["bad_pins"] = 0
            ss["processed"] = (ss["processed"] + [rid])[-20:]
            ss["ack"], ss["last_outcome"] = rid, outcome
            if outcome.ok:
                ss["reset_token"] += 1   # limpia el PIN del formulario
            st.rerun()                   # entrega el "ack" al componente para rehabilitar botones

    outcome = ss["last_outcome"]
    if outcome is not None:
        {"success": st.success, "warning": st.warning, "error": st.error}[outcome.level](outcome.message)

