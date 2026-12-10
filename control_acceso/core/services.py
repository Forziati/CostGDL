"""Piezas compartidas por las vistas de Streamlit: configuración, repositorio y estilo."""
from __future__ import annotations

import streamlit as st

from core.config import ConfigError, Settings, settings_from_mapping
from core.repository import RepositoryError
from core.security import hash_password, password_problems
from core.sqlite_repository import SqliteRepository


def _secrets_as_dict() -> dict:
    out = {}
    for section, value in st.secrets.items():
        out[section] = dict(value) if hasattr(value, "items") else value
    return out


@st.cache_resource(show_spinner=False)
def get_settings() -> Settings:
    return settings_from_mapping(_secrets_as_dict())


@st.cache_resource(show_spinner=False)
def get_repository() -> SqliteRepository:
    settings = get_settings()
    repo = SqliteRepository(settings.db_path)
    _bootstrap_admin(repo, settings)
    return repo


def _bootstrap_admin(repo: SqliteRepository, settings: Settings) -> None:
    """Crea el primer administrador desde los secretos si todavía no existe ninguno.

    Necesario en hospedajes sin disco persistente (la BD puede reiniciarse vacía)."""
    user, password = settings.bootstrap_admin_user, settings.bootstrap_admin_password
    if not user or not password or repo.count_admins() > 0:
        return
    if password_problems(password):
        raise ConfigError("admin.password es débil: " + " ".join(password_problems(password)))
    repo.create_admin(user, hash_password(password))


def load_or_stop() -> tuple[Settings, SqliteRepository]:
    """Devuelve (settings, repo) o muestra un error de configuración y detiene la página."""
    try:
        return get_settings(), get_repository()
    except ConfigError as exc:
        st.error(f"Configuración incompleta: {exc} Consulta el README (paso 2).")
    except RepositoryError as exc:
        st.error(f"No se pudo abrir la base de datos: {exc}")
    except Exception:
        st.error("No se pudo leer la configuración. Revisa `secrets.toml` / los secretos de Streamlit Cloud.")
    st.stop()


def client_ip() -> str:
    """IP aproximada del cliente según los encabezados del proxy (no es infalible)."""
    try:
        headers = st.context.headers
        forwarded = headers.get("X-Forwarded-For") or headers.get("X-Real-Ip") or ""
        return forwarded.split(",")[0].strip()
    except Exception:
        return ""


CSS = """
<style>
  :root { --navy:#0B2545; --green:#1B9E5A; }
  [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"], [data-testid="stSidebarNav"],
  footer, #MainMenu, [data-testid="stHeader"], [data-testid="stToolbar"],
  [data-testid="stAppDeployButton"], [data-testid="stDecoration"], .viewerBadge_container__r5tak
  { display:none !important; }   /* oculta Share / GitHub / editar del hospedaje */
  .block-container { padding-top: 2rem; }
  h1, h2, h3 { color: var(--navy); }
  .acc-title { text-align:center; font-weight:800; letter-spacing:.06em; color:var(--navy);
               font-size:1.9rem; margin:0 0 .2rem 0; }
  .acc-project { text-align:center; color:#33475f; font-size:1.1rem; margin-bottom:1rem; }
  .stButton > button[kind="primary"], .stDownloadButton > button[kind="primary"] {
      background: var(--green); border-color: var(--green); }
  div[data-testid="stMetric"] { background:#F4F7FB; border:1px solid #D5DCE6; border-radius:12px; padding:12px 16px; }
  div[data-testid="stMetricValue"] { color: var(--navy); }
  div[data-testid="stAlert"] p { font-size: 1.05rem; }
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)
