"""Repositorio SQLite (sin servicios externos). Consultas siempre parametrizadas.

Concurrencia: cada operación abre su propia conexión (Streamlit atiende sesiones en
hilos) y las escrituras que dependen del estado previo usan `BEGIN IMMEDIATE`, que
serializa a los escritores: dos peticiones simultáneas del mismo trabajador no pueden
crear dos entradas seguidas ni una salida sin entrada.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from core.repository import DuplicatePinError, RepositoryError
from core.timeutil import LOCAL_TZ, parse_ts

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "database.sql"
VALID = "('valid','manual')"
REQUIRED_TABLES = {"projects", "workers", "admins", "attendance", "audit_logs"}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SqliteRepository:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._conn() as con:
                con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
                con.execute("pragma journal_mode=wal")
        except (OSError, sqlite3.Error) as exc:
            raise RepositoryError(f"No se pudo abrir la base de datos en {self.path}.") from exc

    # ------------------------------------------------------------ infraestructura
    @contextmanager
    def _conn(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("pragma foreign_keys=on")
        try:
            if write:
                con.execute("begin immediate")
            yield con
            if write:
                con.execute("commit")
        except sqlite3.IntegrityError as exc:
            self._rollback(con)
            if "pin_hash" in str(exc):
                raise DuplicatePinError("PIN duplicado.") from exc
            raise RepositoryError("La base de datos rechazó el dato (restricción).") from exc
        except sqlite3.Error as exc:
            self._rollback(con)
            raise RepositoryError("Error de base de datos.") from exc
        except BaseException:
            self._rollback(con)
            raise
        finally:
            con.close()

    @staticmethod
    def _rollback(con: sqlite3.Connection) -> None:
        try:
            con.execute("rollback")
        except sqlite3.Error:
            pass

    @staticmethod
    def _worker(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["active"] = bool(d["active"])
        return d

    # ----------------------------------------------------------------- proyecto
    def get_project(self) -> dict | None:
        with self._conn() as con:
            row = con.execute("select * from projects where active = 1 limit 1").fetchone()
        return dict(row) if row else None

    def update_project(self, project_id: int, values: dict) -> None:
        allowed = {"name", "latitude", "longitude", "allowed_radius_m", "max_gps_accuracy_m",
                   "location_retention_days"}
        data = {k: v for k, v in values.items() if k in allowed}
        sets = ", ".join(f"{k} = ?" for k in data) + ", updated_at = ?"
        with self._conn(write=True) as con:
            con.execute(f"update projects set {sets} where id = ?",
                        (*data.values(), _iso(_now()), project_id))

    # ------------------------------------------------------------- trabajadores
    def find_worker_by_pin_hash(self, pin_hash: str) -> dict | None:
        with self._conn() as con:
            row = con.execute('select id, full_name, company, "position" as position, active '
                              "from workers where pin_hash = ?", (pin_hash,)).fetchone()
        return self._worker(row) if row else None

    def list_workers(self) -> list[dict]:
        with self._conn() as con:
            rows = con.execute('select id, full_name, company, "position" as position, active, '
                               "created_at, pin_updated_at from workers order by full_name").fetchall()
        return [self._worker(r) for r in rows]

    def create_worker(self, full_name: str, company: str, position: str, pin_hash: str) -> dict:
        with self._conn(write=True) as con:
            cur = con.execute('insert into workers (full_name, company, "position", pin_hash) '
                              "values (?, ?, ?, ?)", (full_name, company, position, pin_hash))
            return {"id": cur.lastrowid, "full_name": full_name, "company": company, "position": position}

    def update_worker(self, worker_id: int, values: dict) -> None:
        cols = {"full_name": "full_name", "company": "company", "position": '"position"', "active": "active"}
        data = {cols[k]: (int(v) if k == "active" else v) for k, v in values.items() if k in cols}
        if not data:
            return
        sets = ", ".join(f"{c} = ?" for c in data)
        with self._conn(write=True) as con:
            con.execute(f"update workers set {sets} where id = ?", (*data.values(), worker_id))

    def set_worker_pin(self, worker_id: int, pin_hash: str) -> None:
        with self._conn(write=True) as con:
            con.execute("update workers set pin_hash = ?, pin_updated_at = ? where id = ?",
                        (pin_hash, _iso(_now()), worker_id))

    # ---------------------------------------------------------------- auditoría
    def recent_pin_failures(self, client_key: str, minutes: int) -> tuple[int, int]:
        since = _iso(_now() - timedelta(minutes=minutes))
        with self._conn() as con:
            row = con.execute(
                "select coalesce(sum(client_key = ?), 0) as c, count(*) as g from audit_logs "
                "where event_type = 'pin_failed' and timestamp_utc > ?", (client_key, since)).fetchone()
        return int(row["c"]), int(row["g"])

    def log_audit(self, event_type: str, *, worker_id: int | None = None, details: dict | None = None,
                  client_key: str | None = None, actor: str | None = None) -> None:
        try:
            with self._conn(write=True) as con:
                con.execute("insert into audit_logs (event_type, worker_id, timestamp_utc, details, "
                            "client_key, actor) values (?, ?, ?, ?, ?, ?)",
                            (event_type, worker_id, _iso(_now()), json.dumps(details or {}), client_key, actor))
        except RepositoryError:
            pass  # la auditoría nunca debe impedir responder al usuario

    def fetch_audit(self, start: datetime, end: datetime, event_types: list[str] | None = None,
                    limit: int = 5000) -> list[dict]:
        sql = ("select a.id, a.event_type, a.worker_id, a.timestamp_utc, a.details, a.actor, "
               "w.full_name, w.company from audit_logs a left join workers w on w.id = a.worker_id "
               "where a.timestamp_utc >= ? and a.timestamp_utc < ?")
        args: list = [_iso(start), _iso(end)]
        if event_types:
            sql += f" and a.event_type in ({','.join('?' * len(event_types))})"
            args += event_types
        sql += " order by a.timestamp_utc desc, a.id desc limit ?"
        with self._conn() as con:
            rows = con.execute(sql, (*args, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"] or "{}")
            d["workers"] = {"full_name": d.pop("full_name"), "company": d.pop("company")} if d["worker_id"] else None
            out.append(d)
        return out

    # --------------------------------------------------------------- asistencia
    def register_movement(self, worker_id: int, movement: str, lat: float, lon: float,
                          accuracy: float, distance: float, request_id: str) -> dict:
        with self._conn(write=True) as con:
            dup = con.execute("select id, movement_type, timestamp_utc from attendance where request_id = ?",
                              (request_id,)).fetchone()
            if dup:
                return {"ok": True, "duplicate": True, **dict(dup)}
            if not con.execute("select 1 from workers where id = ? and active = 1", (worker_id,)).fetchone():
                return {"ok": False, "code": "TRABAJADOR_INACTIVO"}
            last = self._last_movement(con, worker_id)
            if movement == "entrada" and last and last["movement_type"] == "entrada":
                return {"ok": False, "code": "ENTRADA_ABIERTA"}
            if movement == "salida" and (not last or last["movement_type"] == "salida"):
                return {"ok": False, "code": "SIN_ENTRADA_ABIERTA"}
            ts = _iso(_now())
            if last and ts < last["timestamp_utc"]:   # reloj retrocedido: se conserva el orden
                ts = last["timestamp_utc"]
            cur = con.execute(
                "insert into attendance (worker_id, movement_type, timestamp_utc, latitude, longitude, "
                "accuracy_m, distance_from_site_m, status, request_id) values (?,?,?,?,?,?,?,'valid',?)",
                (worker_id, movement, ts, lat, lon, accuracy, distance, request_id))
            return {"ok": True, "duplicate": False, "id": cur.lastrowid,
                    "movement_type": movement, "timestamp_utc": ts}

    @staticmethod
    def _last_movement(con: sqlite3.Connection, worker_id: int):
        return con.execute(
            f"select movement_type, timestamp_utc from attendance where worker_id = ? and status in {VALID} "
            "order by timestamp_utc desc, id desc limit 1", (worker_id,)).fetchone()

    def manual_exit(self, worker_id: int, when: datetime, note: str) -> dict:
        ts = _iso(when)
        if when > _now():
            return {"ok": False, "code": "HORA_FUTURA"}
        with self._conn(write=True) as con:
            last = self._last_movement(con, worker_id)
            if not last or last["movement_type"] != "entrada":
                return {"ok": False, "code": "SIN_ENTRADA_ABIERTA"}
            if ts < last["timestamp_utc"]:
                return {"ok": False, "code": "HORA_ANTERIOR_AL_ULTIMO_MOVIMIENTO"}
            cur = con.execute("insert into attendance (worker_id, movement_type, timestamp_utc, status, note) "
                              "values (?, 'salida', ?, 'manual', ?)", (worker_id, ts, note[:300]))
            return {"ok": True, "id": cur.lastrowid, "timestamp_utc": ts}

    def worker_status(self) -> list[dict]:
        sub = (f"select {{c}} from attendance a where a.worker_id = w.id and a.status in {VALID} "
               "order by a.timestamp_utc desc, a.id desc limit 1")
        sql = ('select w.id as worker_id, w.full_name, w.company, w."position" as position, w.active, '
               f"({sub.format(c='a.movement_type')}) as last_movement, "
               f"({sub.format(c='a.timestamp_utc')}) as last_timestamp from workers w order by w.full_name")
        with self._conn() as con:
            return [self._worker(r) for r in con.execute(sql).fetchall()]

    def daily_counts(self, since: datetime, tz: str) -> list[dict]:
        with self._conn() as con:
            rows = con.execute(f"select timestamp_utc, movement_type from attendance "
                               f"where timestamp_utc >= ? and status in {VALID}", (_iso(since),)).fetchall()
        counts: dict[tuple[str, str], int] = {}
        for r in rows:
            day = parse_ts(r["timestamp_utc"]).astimezone(LOCAL_TZ).date().isoformat()
            counts[(day, r["movement_type"])] = counts.get((day, r["movement_type"]), 0) + 1
        return [{"day": d, "movement_type": m, "total": n} for (d, m), n in sorted(counts.items())]

    def fetch_attendance(self, start: datetime, end: datetime, worker_ids: list[int] | None = None,
                         movement: str | None = None, limit: int = 20000) -> list[dict]:
        if worker_ids is not None and not worker_ids:
            return []
        sql = ('select a.id, a.worker_id, a.movement_type, a.timestamp_utc, a.latitude, a.longitude, '
               'a.accuracy_m, a.distance_from_site_m, a.status, a.note, w.full_name, w.company, '
               'w."position" as position from attendance a join workers w on w.id = a.worker_id '
               'where a.timestamp_utc >= ? and a.timestamp_utc < ?')
        args: list = [_iso(start), _iso(end)]
        if worker_ids is not None:
            sql += f" and a.worker_id in ({','.join('?' * len(worker_ids))})"
            args += worker_ids
        if movement:
            sql += " and a.movement_type = ?"
            args.append(movement)
        sql += " order by a.timestamp_utc desc, a.id desc limit ?"
        with self._conn() as con:
            rows = con.execute(sql, (*args, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["workers"] = {k: d.pop(k) for k in ("full_name", "company", "position")}
            out.append(d)
        return out

    def purge_location_data(self, days: int) -> dict:
        cut = _iso(_now() - timedelta(days=max(days, 7)))
        with self._conn(write=True) as con:
            att = con.execute("update attendance set latitude = null, longitude = null where timestamp_utc < ? "
                              "and (latitude is not null or longitude is not null)", (cut,)).rowcount
            aud = 0
            for r in con.execute("select id, details from audit_logs where timestamp_utc < ?", (cut,)).fetchall():
                d = json.loads(r["details"] or "{}")
                if "lat" in d or "lon" in d:
                    d.pop("lat", None); d.pop("lon", None)
                    con.execute("update audit_logs set details = ? where id = ?", (json.dumps(d), r["id"]))
                    aud += 1
            pin = con.execute("delete from audit_logs where event_type = 'pin_failed' and timestamp_utc < ?",
                              (cut,)).rowcount
        return {"attendance_rows": att, "audit_rows": aud, "pin_failed_deleted": pin}

    # ------------------------------------------------------------ administradores
    def get_admin(self, username: str) -> dict | None:
        with self._conn() as con:
            row = con.execute("select * from admins where username = ?", (username,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["active"] = bool(d["active"])
        return d

    def count_admins(self) -> int:
        with self._conn() as con:
            return int(con.execute("select count(*) from admins").fetchone()[0])

    def create_admin(self, username: str, password_hash: str) -> None:
        with self._conn(write=True) as con:
            con.execute("insert into admins (username, password_hash) values (?, ?)", (username, password_hash))

    def update_admin(self, admin_id: int, values: dict) -> None:
        allowed = {"password_hash", "active", "failed_attempts", "locked_until", "last_login_at"}
        data = {k: (int(v) if k == "active" else v) for k, v in values.items() if k in allowed}
        if data:
            sets = ", ".join(f"{k} = ?" for k in data)
            with self._conn(write=True) as con:
                con.execute(f"update admins set {sets} where id = ?", (*data.values(), admin_id))

    # --------------------------------------------------------- copias de seguridad
    def export_backup(self) -> bytes:
        """Copia consistente de toda la base de datos (archivo .db)."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "backup.db"
            try:
                src = sqlite3.connect(self.path)
                dst = sqlite3.connect(target)
                with dst:
                    src.backup(dst)
                src.close(); dst.close()
            except sqlite3.Error as exc:
                raise RepositoryError("No se pudo crear la copia de seguridad.") from exc
            return target.read_bytes()

    def restore_backup(self, data: bytes) -> None:
        """Reemplaza el contenido por el de una copia previa (se valida antes de tocar nada)."""
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "restore.db"
            src_path.write_bytes(data)
            try:
                src = sqlite3.connect(src_path)
                tables = {r[0] for r in src.execute("select name from sqlite_master where type='table'")}
                if not REQUIRED_TABLES <= tables or src.execute("pragma integrity_check").fetchone()[0] != "ok":
                    src.close()
                    raise RepositoryError("El archivo no es una copia válida de esta aplicación.")
                dst = sqlite3.connect(self.path, timeout=15)
                with dst:
                    src.backup(dst)
                src.close(); dst.close()
            except sqlite3.Error as exc:
                raise RepositoryError("El archivo no es una base de datos válida.") from exc
