-- =====================================================================
--  CONTROL DE ACCESO · Esquema SQLite
--  Lo aplica automáticamente la aplicación al iniciar (idempotente).
--  Archivo de datos: data/control_acceso.db  (configurable en secrets)
--
--  Las marcas de tiempo se guardan en UTC como texto ISO-8601 con
--  microsegundos ("2026-12-10T22:50:55.674362+00:00"), que ordena bien.
-- =====================================================================

create table if not exists projects (
    id                      integer primary key autoincrement,
    name                    text    not null check (length(name) between 1 and 120),
    latitude                real    not null check (latitude  between  -90 and  90),
    longitude               real    not null check (longitude between -180 and 180),
    allowed_radius_m        integer not null default 300 check (allowed_radius_m between 10 and 5000),
    max_gps_accuracy_m      integer not null default 50  check (max_gps_accuracy_m between 5 and 500),
    location_retention_days integer not null default 90  check (location_retention_days between 7 and 3650),
    active                  integer not null default 1 check (active in (0, 1)),
    updated_at              text    not null default (strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'))
);
create unique index if not exists projects_one_active on projects (active) where active = 1;

create table if not exists workers (
    id             integer primary key autoincrement,
    full_name      text not null check (length(trim(full_name)) between 3 and 120),
    company        text not null check (length(trim(company))   between 1 and 120),
    "position"     text not null check (length(trim("position")) between 1 and 120),
    pin_hash       text not null,
    active         integer not null default 1 check (active in (0, 1)),
    created_at     text not null default (strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now')),
    pin_updated_at text not null default (strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'))
);
-- El PIN identifica al trabajador => su hash debe ser único (sin reutilización).
create unique index if not exists workers_pin_hash_uq on workers (pin_hash);
create index if not exists workers_company_idx on workers (company);

create table if not exists admins (
    id              integer primary key autoincrement,
    username        text not null unique check (length(username) between 3 and 40),
    password_hash   text not null,
    active          integer not null default 1 check (active in (0, 1)),
    failed_attempts integer not null default 0,
    locked_until    text,
    last_login_at   text,
    created_at      text not null default (strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'))
);

-- Solo movimientos ACEPTADOS. Los rechazados van a audit_logs.
create table if not exists attendance (
    id                   integer primary key autoincrement,
    worker_id            integer not null references workers(id) on delete restrict,
    movement_type        text    not null check (movement_type in ('entrada', 'salida')),
    timestamp_utc        text    not null,
    latitude             real    check (latitude  between  -90 and  90),
    longitude            real    check (longitude between -180 and 180),
    accuracy_m           real    check (accuracy_m >= 0),
    distance_from_site_m real    check (distance_from_site_m >= 0),
    status               text    not null default 'valid' check (status in ('valid', 'manual')),
    request_id           text,   -- idempotencia: evita duplicados por doble clic / reintento
    note                 text
);
create unique index if not exists attendance_request_uq on attendance (request_id) where request_id is not null;
create index if not exists attendance_worker_ts_ix on attendance (worker_id, timestamp_utc desc);
create index if not exists attendance_ts_ix on attendance (timestamp_utc desc);

create table if not exists audit_logs (
    id            integer primary key autoincrement,
    event_type    text not null,
    worker_id     integer references workers(id) on delete set null,
    timestamp_utc text not null,
    details       text not null default '{}',   -- JSON
    client_key    text,                         -- huella HMAC del cliente; nunca la IP en claro
    actor         text                          -- administrador que ejecutó la acción
);
create index if not exists audit_event_ts_ix on audit_logs (event_type, timestamp_utc desc);
create index if not exists audit_client_ts_ix on audit_logs (client_key, timestamp_utc desc);

-- La asistencia no se edita ni se borra (solo la purga de coordenadas puede poner lat/lon en NULL).
create trigger if not exists attendance_no_delete before delete on attendance
begin select raise(abort, 'ATTENDANCE_IMMUTABLE'); end;

create trigger if not exists attendance_no_edit
before update of worker_id, movement_type, timestamp_utc, status, request_id, accuracy_m, distance_from_site_m
on attendance
begin select raise(abort, 'ATTENDANCE_IMMUTABLE'); end;

-- Proyecto inicial (edítalo luego desde el panel).
insert into projects (name, latitude, longitude, allowed_radius_m, max_gps_accuracy_m)
select 'Proyecto de construcción', 19.432608, -99.133209, 300, 50
 where not exists (select 1 from projects);
