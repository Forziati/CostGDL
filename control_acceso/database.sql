-- =====================================================================
--  CONTROL DE ACCESO · Esquema de base de datos (Supabase / PostgreSQL)
--  Ejecutar completo en: Supabase → SQL Editor → New query → Run.
--  Es idempotente: puede ejecutarse más de una vez.
--
--  Modelo de seguridad:
--   * RLS activado en TODAS las tablas y SIN políticas: las claves
--     `anon` / `authenticated` no pueden leer ni escribir nada.
--   * Solo la clave `service_role` (que vive únicamente en los secretos
--     del servidor de Streamlit) accede a los datos.
--   * Las funciones solo son ejecutables por `service_role`.
-- =====================================================================

-- ---------- Proyecto (geocerca) --------------------------------------
create table if not exists public.projects (
    id                      bigint generated always as identity primary key,
    name                    text             not null check (char_length(name) between 1 and 120),
    latitude                double precision not null check (latitude  between  -90 and  90),
    longitude               double precision not null check (longitude between -180 and 180),
    allowed_radius_m        integer          not null default 300 check (allowed_radius_m between 10 and 5000),
    max_gps_accuracy_m      integer          not null default 50  check (max_gps_accuracy_m between 5 and 500),
    location_retention_days integer          not null default 90  check (location_retention_days between 7 and 3650),
    active                  boolean          not null default true,
    updated_at              timestamptz      not null default now()
);
-- Solo un proyecto activo a la vez.
create unique index if not exists projects_one_active on public.projects (active) where active;

-- ---------- Trabajadores ---------------------------------------------
create table if not exists public.workers (
    id             bigint generated always as identity primary key,
    full_name      text        not null check (char_length(btrim(full_name)) between 3 and 120),
    company        text        not null check (char_length(btrim(company))   between 1 and 120),
    "position"     text        not null check (char_length(btrim("position")) between 1 and 120),
    pin_hash       text        not null,
    active         boolean     not null default true,
    created_at     timestamptz not null default now(),
    pin_updated_at timestamptz not null default now()
);
-- El PIN identifica al trabajador => su hash debe ser único (sin reutilización).
create unique index if not exists workers_pin_hash_uq on public.workers (pin_hash);
create index        if not exists workers_company_idx on public.workers (company);
create index        if not exists workers_active_idx  on public.workers (active);

-- ---------- Administradores ------------------------------------------
create table if not exists public.admins (
    id              bigint generated always as identity primary key,
    username        text        not null unique check (username ~ '^[a-z0-9._-]{3,40}$'),
    password_hash   text        not null,
    active          boolean     not null default true,
    failed_attempts integer     not null default 0,
    locked_until    timestamptz,
    last_login_at   timestamptz,
    created_at      timestamptz not null default now()
);

-- ---------- Asistencia ------------------------------------------------
-- Solo se guardan aquí los movimientos ACEPTADOS. Los rechazados van a audit_logs.
create table if not exists public.attendance (
    id                   bigint generated always as identity primary key,
    worker_id            bigint           not null references public.workers(id) on delete restrict,
    movement_type        text             not null check (movement_type in ('entrada','salida')),
    timestamp_utc        timestamptz      not null default now(),
    latitude             double precision check (latitude  between  -90 and  90),
    longitude            double precision check (longitude between -180 and 180),
    accuracy_m           real             check (accuracy_m >= 0),
    distance_from_site_m real             check (distance_from_site_m >= 0),
    status               text             not null default 'valid' check (status in ('valid','manual')),
    request_id           uuid,            -- idempotencia: evita duplicados por doble clic / reintento
    note                 text
);
create unique index if not exists attendance_request_uq   on public.attendance (request_id) where request_id is not null;
create index        if not exists attendance_worker_ts_ix on public.attendance (worker_id, timestamp_utc desc);
create index        if not exists attendance_ts_ix        on public.attendance (timestamp_utc desc);

-- ---------- Auditoría -------------------------------------------------
create table if not exists public.audit_logs (
    id            bigint generated always as identity primary key,
    event_type    text        not null,
    worker_id     bigint      references public.workers(id) on delete set null,
    timestamp_utc timestamptz not null default now(),
    details       jsonb       not null default '{}'::jsonb,
    client_key    text,       -- huella (HMAC) del cliente; nunca la IP en claro
    actor         text        -- administrador que ejecutó la acción, si aplica
);
create index if not exists audit_event_ts_ix  on public.audit_logs (event_type, timestamp_utc desc);
create index if not exists audit_client_ts_ix on public.audit_logs (client_key, timestamp_utc desc) where client_key is not null;
create index if not exists audit_worker_ix    on public.audit_logs (worker_id, timestamp_utc desc);

-- ---------- Consistencia de entradas/salidas (a nivel de BD) ----------
-- Se ejecuta ANTES de cada INSERT en attendance y serializa por trabajador
-- (bloqueo de su fila), de modo que ni dos peticiones simultáneas pueden
-- crear dos entradas seguidas o una salida sin entrada.
create or replace function public.enforce_attendance_sequence()
returns trigger language plpgsql as $$
declare
    v_last_type text;
    v_last_ts   timestamptz;
begin
    perform 1 from public.workers where id = new.worker_id for update;

    -- La hora la fija el servidor de BD, después de obtener el bloqueo.
    if new.status = 'valid' then
        new.timestamp_utc := clock_timestamp();
    end if;

    select movement_type, timestamp_utc into v_last_type, v_last_ts
      from public.attendance
     where worker_id = new.worker_id and status in ('valid','manual')
     order by timestamp_utc desc, id desc
     limit 1;

    if new.movement_type = 'entrada' and v_last_type = 'entrada' then
        raise exception 'ENTRADA_ABIERTA';
    end if;
    if new.movement_type = 'salida' and (v_last_type is null or v_last_type = 'salida') then
        raise exception 'SIN_ENTRADA_ABIERTA';
    end if;
    if v_last_ts is not null and new.timestamp_utc < v_last_ts then
        raise exception 'HORA_ANTERIOR_AL_ULTIMO_MOVIMIENTO';
    end if;
    return new;
end $$;

drop trigger if exists attendance_sequence on public.attendance;
create trigger attendance_sequence
    before insert on public.attendance
    for each row execute function public.enforce_attendance_sequence();

-- La asistencia no se edita ni se borra desde la aplicación (solo la purga
-- de coordenadas, que usa este mismo permiso de sesión).
create or replace function public.attendance_immutable()
returns trigger language plpgsql as $$
begin
    if tg_op = 'DELETE' then
        raise exception 'ATTENDANCE_IMMUTABLE';
    end if;
    if current_setting('app.allow_purge', true) = 'on' then
        if (new.worker_id, new.movement_type, new.timestamp_utc, new.status)
           is not distinct from (old.worker_id, old.movement_type, old.timestamp_utc, old.status) then
            return new;
        end if;
    end if;
    raise exception 'ATTENDANCE_IMMUTABLE';
end $$;

drop trigger if exists attendance_no_edit on public.attendance;
create trigger attendance_no_edit
    before update or delete on public.attendance
    for each row execute function public.attendance_immutable();

-- ---------- Funciones (RPC) ------------------------------------------
-- Registro atómico e idempotente de un movimiento ya validado por el servidor.
create or replace function public.register_movement(
    p_worker_id  bigint,
    p_movement   text,
    p_lat        double precision,
    p_lon        double precision,
    p_accuracy   real,
    p_distance   real,
    p_request_id uuid
) returns jsonb
language plpgsql security definer set search_path = public as $$
declare
    v_row public.attendance%rowtype;
begin
    select * into v_row from public.attendance where request_id = p_request_id;
    if found then
        return jsonb_build_object('ok', true, 'duplicate', true, 'id', v_row.id,
                                  'movement_type', v_row.movement_type,
                                  'timestamp_utc', v_row.timestamp_utc);
    end if;

    perform 1 from public.workers where id = p_worker_id and active;
    if not found then
        return jsonb_build_object('ok', false, 'code', 'TRABAJADOR_INACTIVO');
    end if;

    begin
        insert into public.attendance
               (worker_id, movement_type, latitude, longitude, accuracy_m, distance_from_site_m, status, request_id)
        values (p_worker_id, p_movement, p_lat, p_lon, p_accuracy, p_distance, 'valid', p_request_id)
        returning * into v_row;
    exception
        when unique_violation then   -- carrera sobre el mismo request_id
            select * into v_row from public.attendance where request_id = p_request_id;
            return jsonb_build_object('ok', true, 'duplicate', true, 'id', v_row.id,
                                      'movement_type', v_row.movement_type,
                                      'timestamp_utc', v_row.timestamp_utc);
        when raise_exception then
            if sqlerrm in ('ENTRADA_ABIERTA','SIN_ENTRADA_ABIERTA') then
                return jsonb_build_object('ok', false, 'code', sqlerrm);
            end if;
            raise;
    end;

    return jsonb_build_object('ok', true, 'duplicate', false, 'id', v_row.id,
                              'movement_type', v_row.movement_type,
                              'timestamp_utc', v_row.timestamp_utc);
end $$;

-- Cierre manual de un turno olvidado (solo administrador, desde la app).
create or replace function public.admin_manual_exit(
    p_worker_id bigint, p_timestamp timestamptz, p_note text
) returns jsonb
language plpgsql security definer set search_path = public as $$
declare
    v_row public.attendance%rowtype;
begin
    if p_timestamp > now() then
        return jsonb_build_object('ok', false, 'code', 'HORA_FUTURA');
    end if;
    begin
        insert into public.attendance (worker_id, movement_type, timestamp_utc, status, note)
        values (p_worker_id, 'salida', p_timestamp, 'manual', left(p_note, 300))
        returning * into v_row;
    exception when raise_exception then
        if sqlerrm in ('SIN_ENTRADA_ABIERTA','HORA_ANTERIOR_AL_ULTIMO_MOVIMIENTO') then
            return jsonb_build_object('ok', false, 'code', sqlerrm);
        end if;
        raise;
    end;
    return jsonb_build_object('ok', true, 'id', v_row.id, 'timestamp_utc', v_row.timestamp_utc);
end $$;

-- Intentos de PIN fallidos recientes (por cliente y globales) para limitar fuerza bruta.
create or replace function public.recent_pin_failures(p_client_key text, p_minutes integer)
returns jsonb language sql stable security definer set search_path = public as $$
    select jsonb_build_object(
        'client', count(*) filter (where client_key = p_client_key),
        'global', count(*))
      from public.audit_logs
     where event_type = 'pin_failed'
       and timestamp_utc > now() - make_interval(mins => p_minutes);
$$;

-- Estado actual de cada trabajador (último movimiento válido o manual).
create or replace function public.worker_status()
returns table (worker_id bigint, full_name text, company text, "position" text,
               active boolean, last_movement text, last_timestamp timestamptz)
language sql stable security definer set search_path = public as $$
    select w.id, w.full_name, w.company, w."position", w.active, a.movement_type, a.timestamp_utc
      from public.workers w
      left join lateral (
          select movement_type, timestamp_utc
            from public.attendance
           where worker_id = w.id and status in ('valid','manual')
           order by timestamp_utc desc, id desc
           limit 1) a on true
     order by w.full_name;
$$;

-- Conteo diario de movimientos en la zona horaria indicada.
create or replace function public.daily_counts(p_from timestamptz, p_tz text)
returns table (day date, movement_type text, total bigint)
language sql stable security definer set search_path = public as $$
    select (timestamp_utc at time zone p_tz)::date, movement_type, count(*)
      from public.attendance
     where timestamp_utc >= p_from and status in ('valid','manual')
     group by 1, 2
     order by 1;
$$;

-- Minimización de datos: elimina coordenadas antiguas (conserva la hora y el estado).
create or replace function public.purge_location_data(p_days integer)
returns jsonb language plpgsql security definer set search_path = public as $$
declare
    v_cut  timestamptz := now() - make_interval(days => greatest(p_days, 7));
    v_att  integer;
    v_aud  integer;
    v_pin  integer;
begin
    perform set_config('app.allow_purge', 'on', true);
    update public.attendance
       set latitude = null, longitude = null
     where timestamp_utc < v_cut and (latitude is not null or longitude is not null);
    get diagnostics v_att = row_count;

    update public.audit_logs
       set details = details - 'lat' - 'lon'
     where timestamp_utc < v_cut and (details ? 'lat' or details ? 'lon');
    get diagnostics v_aud = row_count;

    delete from public.audit_logs where event_type = 'pin_failed' and timestamp_utc < v_cut;
    get diagnostics v_pin = row_count;

    return jsonb_build_object('attendance_rows', v_att, 'audit_rows', v_aud, 'pin_failed_deleted', v_pin);
end $$;

-- ---------- Permisos y RLS -------------------------------------------
alter table public.projects   enable row level security;
alter table public.workers    enable row level security;
alter table public.admins     enable row level security;
alter table public.attendance enable row level security;
alter table public.audit_logs enable row level security;
-- Sin políticas => denegado para anon/authenticated. service_role omite RLS.

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on all tables    in schema public from anon, authenticated;
        revoke all on all sequences in schema public from anon, authenticated;
        revoke all on all functions in schema public from anon, authenticated;
    end if;
end $$;

revoke execute on all functions in schema public from public;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant usage on schema public to service_role;
        grant all on all tables    in schema public to service_role;
        grant all on all sequences in schema public to service_role;
        grant execute on all functions in schema public to service_role;
    end if;
end $$;

-- ---------- Proyecto inicial (edítalo luego desde el panel) -----------
insert into public.projects (name, latitude, longitude, allowed_radius_m, max_gps_accuracy_m)
select 'Proyecto de construcción', 19.432608, -99.133209, 300, 50
 where not exists (select 1 from public.projects);

-- Pide a la API de Supabase (PostgREST) que recargue el esquema para ver las funciones nuevas.
notify pgrst, 'reload schema';
