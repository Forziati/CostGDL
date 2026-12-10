"""Control de acceso y asistencia — punto de entrada.

/        → pantalla del trabajador
/admin   → panel de administración (autenticación independiente)
"""
import streamlit as st

st.set_page_config(page_title="Control de acceso", page_icon="🏗️", layout="centered",
                   initial_sidebar_state="collapsed")

from core import services  # noqa: E402  (después de set_page_config)
from views import admin, worker  # noqa: E402

services.inject_css()

navigation = st.navigation(
    [
        st.Page(worker.page, title="Control de acceso", url_path="acceso", default=True),
        st.Page(admin.page, title="Administración", url_path="admin"),
    ],
    position="hidden",
)
navigation.run()
