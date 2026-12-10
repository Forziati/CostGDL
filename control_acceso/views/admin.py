"""Panel de administración (ruta /admin)."""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from core import services
from core.admin_auth import attempt_login, session_state_valid
from core.exports import (AUDIT_LABELS, audit_dataframe, history_dataframe, to_csv_bytes,
                          to_xlsx_bytes)
from core.repository import DuplicatePinError, RepositoryError
from core.security import hash_password, password_problems, verify_password
from core.timeutil import (LOCAL_TZ, LOCAL_TZ_NAME, fmt_local, local_day_bounds_utc, local_today,
                           parse_ts, to_local, utcnow)
from core.workers import create_worker_with_pin, parse_bulk_csv, reset_worker_pin

NAVY, GREEN = "#0B2545", "#1B9E5A"


# ===================================================================== sesión
def page() -> None:
    settings, repo = services.load_or_stop()
    ss = st.session_state
    now = time.time()

    session = ss.get("admin_session")
    if session and not session_state_valid(session, settings, now):
        ss.pop("admin_session", None)
        st.warning("Tu sesión expiró. Inicia sesión de nuevo.")
        session = None
    if not session:
        _login(repo, settings)
        return
    session["last_seen_ts"] = now

    head, out = st.columns([5, 1])
    head.markdown(f"### Panel de administración · {st.session_state['admin_session']['username']}")
    if out.button("Salir", use_container_width=True):
        repo.log_audit("admin_logout", actor=session["username"])
        for k in ("admin_session", "reveal_pins", "bulk_result"):
            ss.pop(k, None)
        st.rerun()

    try:
        tabs = st.tabs(["📊 Dashboard", "👷 Trabajadores", "🕒 Asistencia", "📜 Historial", "⚙️ Configuración"])
        with tabs[0]:
            _dashboard(repo)
        with tabs[1]:
            _workers(repo, settings, session)
        with tabs[2]:
            _attendance(repo, session)
        with tabs[3]:
            _history(repo)
        with tabs[4]:
            _config(repo, session)
    except RepositoryError as exc:
        st.error(f"Error de base de datos: {exc} Reintenta en unos segundos.")


def _login(repo, settings) -> None:
    st.markdown("### Administración")
    with st.form("admin_login"):
        user = st.text_input("Usuario", autocomplete="username")
        pw = st.text_input("Contraseña", type="password", autocomplete="current-password")
        submitted = st.form_submit_button("Entrar", type="primary", use_container_width=True)
    if submitted:
        try:
            admin, error = attempt_login(repo, settings, user, pw)
        except RepositoryError:
            st.error("No se pudo comunicar con la base de datos. Inténtalo de nuevo.")
            return
        if admin:
            now = time.time()
            st.session_state["admin_session"] = {
                "id": admin["id"], "username": admin["username"], "login_ts": now, "last_seen_ts": now}
            st.rerun()
        st.error(error)
    st.caption("Acceso exclusivo para administradores. Los trabajadores registran su asistencia en la pantalla principal.")


# ================================================================== dashboard
def _dashboard(repo) -> None:
    status = pd.DataFrame(repo.worker_status())
    today = local_today()
    since = local_day_bounds_utc(today - timedelta(days=29))[0]
    counts = pd.DataFrame(repo.daily_counts(since, LOCAL_TZ_NAME))

    active_n = int(status["active"].sum()) if not status.empty else 0
    present = status[status["last_movement"] == "entrada"] if not status.empty else status
    ent_today = _count(counts, today, "entrada")
    sal_today = _count(counts, today, "salida")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Trabajadores activos", active_n)
    c2.metric("Presentes ahora", len(present))
    c3.metric("Ingresos de hoy", ent_today)
    c4.metric("Salidas de hoy", sal_today)

    st.markdown("#### Ingresos diarios (últimos 30 días)")
    days = [today - timedelta(days=i) for i in range(29, -1, -1)]
    values = [_count(counts, d, "entrada") for d in days]
    fig = go.Figure(go.Bar(x=days, y=values, marker_color=GREEN, hovertemplate="%{x|%d/%m/%Y}: %{y} ingresos<extra></extra>"))
    fig.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10), xaxis_title=None,
                      yaxis_title="Ingresos", plot_bgcolor="white", font=dict(color=NAVY))
    fig.update_yaxes(gridcolor="#E3E8EF", rangemode="tozero", dtick=1 if max(values, default=0) < 8 else None)
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    st.markdown("#### Presentes por empresa")
    if present.empty:
        st.info("No hay personal presente en este momento.")
        return
    by_company = present.groupby("company").size().sort_values()
    fig2 = go.Figure(go.Bar(x=by_company.values, y=by_company.index, orientation="h", marker_color=NAVY,
                            text=by_company.values, textposition="outside",
                            hovertemplate="%{y}: %{x} presentes<extra></extra>"))
    fig2.update_layout(height=max(180, 46 * len(by_company) + 60), margin=dict(l=10, r=30, t=10, b=10),
                       plot_bgcolor="white", font=dict(color=NAVY), xaxis_title="Personas")
    fig2.update_xaxes(gridcolor="#E3E8EF", rangemode="tozero")
    st.plotly_chart(fig2, use_container_width=True, config={"displayModeBar": False})

    st.markdown("#### Personal presente")
    table = pd.DataFrame({
        "Trabajador": present["full_name"], "Empresa": present["company"], "Puesto": present["position"],
        "Entrada": present["last_timestamp"].map(lambda v: fmt_local(v, "%d/%m %H:%M")),
    })
    st.dataframe(table, hide_index=True, use_container_width=True)


def _count(counts: pd.DataFrame, day: date, movement: str) -> int:
    if counts.empty:
        return 0
    sel = counts[(pd.to_datetime(counts["day"]).dt.date == day) & (counts["movement_type"] == movement)]
    return int(sel["total"].sum())


# ================================================================ trabajadores
def _workers(repo, settings, session) -> None:
    actor = session["username"]
    _show_revealed_pins()

    workers = pd.DataFrame(repo.list_workers())
    st.markdown("#### Trabajadores")
    if workers.empty:
        st.info("Aún no hay trabajadores. Agrega el primero abajo o importa un CSV.")
    else:
        view = pd.DataFrame({
            "ID": workers["id"], "Nombre": workers["full_name"], "Empresa": workers["company"],
            "Puesto": workers["position"], "Activo": workers["active"].map({True: "Sí", False: "No"}),
            "PIN actualizado": workers["pin_updated_at"].map(lambda v: fmt_local(v, "%d/%m/%Y")),
        })
        st.dataframe(view, hide_index=True, use_container_width=True)

    with st.expander("➕ Nuevo trabajador", expanded=workers.empty):
        with st.form("new_worker", clear_on_submit=True):
            name = st.text_input("Nombre completo")
            company = st.text_input("Empresa contratista")
            position = st.text_input("Puesto o categoría")
            if st.form_submit_button("Crear y generar PIN", type="primary"):
                try:
                    nw = create_worker_with_pin(repo, settings, name, company, position)
                    repo.log_audit("worker_created", worker_id=nw.worker_id, actor=actor)
                    st.session_state["reveal_pins"] = [(nw.full_name, nw.company, nw.pin)]
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

    with st.expander("📥 Carga masiva (CSV)"):
        st.caption("Columnas requeridas: **nombre, empresa, puesto**. Los PIN se generan automáticamente y "
                   "se muestran una sola vez (solo se guarda su hash).")
        up = st.file_uploader("Archivo CSV", type=["csv"], key="bulk_csv")
        if up is not None:
            rows, errors = parse_bulk_csv(up.getvalue())
            for e in errors[:10]:
                st.error(e)
            if rows:
                st.write(f"{len(rows)} trabajador(es) listos para crear.")
                st.dataframe(pd.DataFrame(rows, columns=["Nombre", "Empresa", "Puesto"]).head(10),
                             hide_index=True, use_container_width=True)
                if not errors and st.button("Crear trabajadores y generar PIN", type="primary"):
                    created = []
                    with st.spinner("Creando…"):
                        for n, c, p in rows:
                            nw = create_worker_with_pin(repo, settings, n, c, p)
                            repo.log_audit("worker_created", worker_id=nw.worker_id, actor=actor)
                            created.append((nw.full_name, nw.company, nw.pin))
                    st.session_state["reveal_pins"] = created
                    st.rerun()

    if workers.empty:
        return
    with st.expander("✏️ Editar, activar/desactivar o restablecer PIN"):
        options = {f"{r.id} · {r.full_name} ({r.company})": int(r.id) for r in workers.itertuples()}
        label = st.selectbox("Trabajador", list(options))
        wid = options[label]
        row = workers[workers["id"] == wid].iloc[0]
        with st.form(f"edit_{wid}"):
            name = st.text_input("Nombre completo", row["full_name"])
            company = st.text_input("Empresa contratista", row["company"])
            position = st.text_input("Puesto o categoría", row["position"])
            active = st.checkbox("Activo (puede registrar asistencia)", bool(row["active"]))
            if st.form_submit_button("Guardar cambios", type="primary"):
                if len(name.strip()) < 3 or not company.strip() or not position.strip():
                    st.error("Nombre (mín. 3 caracteres), empresa y puesto son obligatorios.")
                else:
                    repo.update_worker(wid, {"full_name": " ".join(name.split()), "company": " ".join(company.split()),
                                             "position": " ".join(position.split()), "active": active})
                    repo.log_audit("worker_updated", worker_id=wid, actor=actor, details={"active": active})
                    st.success("Cambios guardados.")
                    st.rerun()
        st.caption("Restablecer el PIN invalida el anterior de inmediato.")
        if st.button("🔑 Restablecer PIN", key=f"reset_{wid}"):
            pin = reset_worker_pin(repo, settings, wid)
            repo.log_audit("pin_reset", worker_id=wid, actor=actor)
            st.session_state["reveal_pins"] = [(row["full_name"], row["company"], pin)]
            st.rerun()


def _show_revealed_pins() -> None:
    reveal = st.session_state.get("reveal_pins")
    if not reveal:
        return
    st.warning("**Anota o descarga estos PIN ahora.** No se pueden volver a consultar: en la base de datos "
               "solo queda su hash. Entrégalos de forma privada a cada trabajador.")
    df = pd.DataFrame(reveal, columns=["Nombre", "Empresa", "PIN"])
    st.dataframe(df, hide_index=True, use_container_width=True)
    c1, c2 = st.columns(2)
    c1.download_button("⬇️ Descargar PIN (CSV)", to_csv_bytes(df), "pins_nuevos.csv", "text/csv", use_container_width=True)
    if c2.button("Ya los guardé · ocultar", type="primary", use_container_width=True):
        st.session_state.pop("reveal_pins", None)
        st.rerun()


# =================================================================== asistencia
def _attendance(repo, session) -> None:
    actor = session["username"]
    today = local_today()
    start, end = local_day_bounds_utc(today)
    status = pd.DataFrame(repo.worker_status())
    movements = repo.fetch_attendance(start, end)

    entradas = sum(1 for m in movements if m["movement_type"] == "entrada")
    salidas = len(movements) - entradas
    present = status[status["last_movement"] == "entrada"] if not status.empty else status
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Activos", int(status["active"].sum()) if not status.empty else 0)
    c2.metric("Presentes", len(present))
    c3.metric("Entradas hoy", entradas)
    c4.metric("Salidas hoy", salidas)

    st.markdown("#### Último movimiento de cada trabajador")
    if status.empty:
        st.info("Sin trabajadores registrados.")
    else:
        def estado(v):
            return {"entrada": "🟢 Presente", "salida": "⚪ Fuera"}.get(v, "— Sin registros")
        table = pd.DataFrame({
            "Trabajador": status["full_name"], "Empresa": status["company"],
            "Activo": status["active"].map({True: "Sí", False: "No"}),
            "Estado": status["last_movement"].map(estado),
            "Último movimiento": status["last_timestamp"].map(lambda v: fmt_local(v, "%d/%m/%Y %H:%M") if isinstance(v, str) else ""),
        })
        st.dataframe(table, hide_index=True, use_container_width=True)

    st.markdown("#### Entradas sin salida registrada")
    hours = st.slider("Marcar como pendiente si la entrada tiene más de (horas)", 6, 48, 16)
    open_rows = []
    if not status.empty:
        for r in present.itertuples():
            elapsed = (utcnow() - parse_ts(r.last_timestamp)).total_seconds() / 3600
            if elapsed >= hours:
                open_rows.append({"id": int(r.worker_id), "Trabajador": r.full_name, "Empresa": r.company,
                                  "Entrada": fmt_local(r.last_timestamp, "%d/%m/%Y %H:%M"),
                                  "Horas abierta": round(elapsed, 1)})
    if not open_rows:
        st.success("No hay entradas abiertas por más de ese tiempo.")
    else:
        df = pd.DataFrame(open_rows)
        st.dataframe(df.drop(columns="id"), hide_index=True, use_container_width=True)
        with st.form("manual_exit"):
            st.caption("Cierre manual de un turno olvidado (queda marcado como «Cierre manual» y auditado).")
            pick = st.selectbox("Trabajador", [f"{r['id']} · {r['Trabajador']}" for r in open_rows])
            now_local = to_local(utcnow())
            d = st.date_input("Fecha de salida", now_local.date(), max_value=now_local.date())
            t = st.time_input("Hora de salida", now_local.time().replace(second=0, microsecond=0))
            note = st.text_input("Motivo", "Olvidó registrar salida")
            if st.form_submit_button("Registrar salida manual", type="primary"):
                when = datetime.combine(d, t, tzinfo=LOCAL_TZ).astimezone(timezone.utc)
                wid = int(pick.split(" · ")[0])
                res = repo.manual_exit(wid, when, note)
                if res.get("ok"):
                    repo.log_audit("manual_exit", worker_id=wid, actor=actor,
                                   details={"timestamp_utc": res["timestamp_utc"], "note": note[:200]})
                    st.success("Salida manual registrada.")
                    st.rerun()
                else:
                    st.error({"HORA_FUTURA": "La hora no puede estar en el futuro.",
                              "HORA_ANTERIOR_AL_ULTIMO_MOVIMIENTO": "La hora es anterior a la entrada del trabajador.",
                              "SIN_ENTRADA_ABIERTA": "El trabajador ya no tiene una entrada abierta."
                              }.get(res.get("code"), "No se pudo registrar la salida."))

    st.markdown("#### Movimientos de hoy")
    if movements:
        st.dataframe(history_dataframe(movements).drop(columns=["Fecha", "Puesto"]), hide_index=True, use_container_width=True)
    else:
        st.info("Todavía no hay movimientos hoy.")


# ==================================================================== historial
def _history(repo) -> None:
    workers = pd.DataFrame(repo.list_workers())
    today = local_today()
    f1, f2 = st.columns(2)
    rng = f1.date_input("Rango de fechas", (today - timedelta(days=6), today), max_value=today)
    movement = f2.selectbox("Movimiento", ["Todos", "Entrada", "Salida"])
    companies = sorted(workers["company"].unique()) if not workers.empty else []
    g1, g2 = st.columns(2)
    sel_companies = g1.multiselect("Empresa", companies)
    pool = workers[workers["company"].isin(sel_companies)] if sel_companies else workers
    names = {f"{r.full_name} (#{r.id})": int(r.id) for r in pool.itertuples()} if not pool.empty else {}
    sel_workers = g2.multiselect("Trabajador", list(names))

    if not (isinstance(rng, tuple) and len(rng) == 2):
        st.info("Selecciona fecha inicial y final.")
        return
    start, end = local_day_bounds_utc(rng[0])[0], local_day_bounds_utc(rng[1])[1]
    ids = None
    if sel_workers:
        ids = [names[n] for n in sel_workers]
    elif sel_companies:
        ids = [int(i) for i in pool["id"]]
    rows = repo.fetch_attendance(start, end, ids, None if movement == "Todos" else movement.lower())
    df = history_dataframe(rows)
    st.caption(f"{len(df)} movimiento(s). Horas en {LOCAL_TZ_NAME}.")
    st.dataframe(df, hide_index=True, use_container_width=True)
    if len(rows) >= 20000:
        st.warning("Se alcanzó el límite de 20 000 filas; acota el rango de fechas.")

    stamp = f"{rng[0]:%Y%m%d}_{rng[1]:%Y%m%d}"
    d1, d2 = st.columns(2)
    d1.download_button("⬇️ Descargar Excel", to_xlsx_bytes(df), f"asistencia_{stamp}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       use_container_width=True, disabled=df.empty)
    d2.download_button("⬇️ Descargar CSV", to_csv_bytes(df), f"asistencia_{stamp}.csv", "text/csv",
                       use_container_width=True, disabled=df.empty)

    with st.expander("🛡️ Auditoría: intentos rechazados y eventos"):
        kinds = st.multiselect("Tipo de evento", list(AUDIT_LABELS.values()),
                               default=[AUDIT_LABELS[k] for k in ("geofence_rejected", "gps_low_accuracy", "sequence_rejected", "inactive_worker_attempt", "pin_failed")])
        inv = {v: k for k, v in AUDIT_LABELS.items()}
        audit = repo.fetch_audit(start, end, [inv[k] for k in kinds] or None)
        adf = audit_dataframe(audit)
        st.dataframe(adf, hide_index=True, use_container_width=True)
        st.download_button("⬇️ Auditoría (CSV)", to_csv_bytes(adf), f"auditoria_{stamp}.csv", "text/csv", disabled=adf.empty)
    st.caption("Los intentos rechazados NO cuentan como asistencia.")


# ================================================================= configuración
def _config(repo, session) -> None:
    actor = session["username"]
    project = repo.get_project()
    st.markdown("#### Proyecto y geocerca")
    if project is None:
        st.error("No hay un proyecto activo. Ejecuta de nuevo `database.sql`.")
        return
    with st.form("project"):
        name = st.text_input("Nombre del proyecto", project["name"], max_chars=120)
        c1, c2 = st.columns(2)
        lat = c1.number_input("Latitud central", -90.0, 90.0, float(project["latitude"]), format="%.6f", step=0.0001)
        lon = c2.number_input("Longitud central", -180.0, 180.0, float(project["longitude"]), format="%.6f", step=0.0001)
        c3, c4, c5 = st.columns(3)
        radius = c3.number_input("Radio autorizado (m)", 10, 5000, int(project["allowed_radius_m"]), step=10)
        acc = c4.number_input("Precisión GPS máx. (m)", 5, 500, int(project["max_gps_accuracy_m"]), step=5)
        days = c5.number_input("Conservar coordenadas (días)", 7, 3650, int(project["location_retention_days"]), step=1)
        if st.form_submit_button("Guardar configuración", type="primary"):
            if not name.strip():
                st.error("El nombre del proyecto es obligatorio.")
            else:
                repo.update_project(project["id"], {
                    "name": " ".join(name.split()), "latitude": lat, "longitude": lon,
                    "allowed_radius_m": int(radius), "max_gps_accuracy_m": int(acc),
                    "location_retention_days": int(days)})
                repo.log_audit("project_updated", actor=actor, details={"radius_m": int(radius), "max_accuracy_m": int(acc)})
                st.success("Configuración guardada.")
                st.rerun()
    st.caption("Tip: en Google Maps, clic derecho sobre el centro de la obra → copia las coordenadas.")
    st.info("**Límites de la geocerca.** Las coordenadas las entrega el navegador del teléfono y pueden ser "
            "falsificadas (apps de GPS falso, herramientas de desarrollo). La geocerca reduce registros "
            "accidentales o remotos, pero **no es prueba infalible de presencia física**. No se usa la IP "
            "como sustituto del GPS.")

    st.markdown("#### Privacidad: retención de ubicación")
    st.write(f"Se pueden borrar las coordenadas de registros con más de **{project['location_retention_days']} días** "
             "(se conservan fecha, hora, tipo de movimiento y estado).")
    if st.button("🧹 Purgar coordenadas antiguas"):
        res = repo.purge_location_data(int(project["location_retention_days"]))
        repo.log_audit("location_purge", actor=actor, details=res)
        st.success(f"Listo: {res.get('attendance_rows', 0)} registros de asistencia y "
                   f"{res.get('audit_rows', 0)} de auditoría sin coordenadas.")

    st.markdown("#### Copia de seguridad")
    st.caption("Los datos viven en un archivo SQLite. En hospedajes sin disco persistente (p. ej. Streamlit "
               "Community Cloud) **se pierden al reiniciar o volver a desplegar**: descarga copias con frecuencia.")
    st.download_button("⬇️ Descargar copia de seguridad (.db)", repo.export_backup(),
                       f"control_acceso_{local_today():%Y%m%d}.db", "application/octet-stream")
    up = st.file_uploader("Restaurar desde una copia (.db) — reemplaza TODOS los datos actuales", type=["db"], key="restore")
    if up is not None and st.checkbox("Entiendo que esto sobrescribe los datos actuales"):
        if st.button("Restaurar copia", type="primary"):
            try:
                repo.restore_backup(up.getvalue())
                repo.log_audit("backup_restored", actor=actor)
                st.success("Copia restaurada. Vuelve a iniciar sesión si tu usuario no existía en ella.")
            except RepositoryError as exc:
                st.error(str(exc))

    with st.expander("🔒 Cambiar mi contraseña"):
        with st.form("pw", clear_on_submit=True):
            cur = st.text_input("Contraseña actual", type="password")
            new = st.text_input("Nueva contraseña", type="password")
            new2 = st.text_input("Repite la nueva contraseña", type="password")
            if st.form_submit_button("Cambiar contraseña"):
                admin = repo.get_admin(actor)
                problems = password_problems(new)
                if not admin or not verify_password(cur, admin["password_hash"]):
                    st.error("La contraseña actual no es correcta.")
                elif new != new2:
                    st.error("Las contraseñas nuevas no coinciden.")
                elif problems:
                    st.error(" ".join(problems))
                else:
                    repo.update_admin(admin["id"], {"password_hash": hash_password(new)})
                    st.success("Contraseña actualizada.")
