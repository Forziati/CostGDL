# Control de acceso y asistencia con PIN y geolocalización

Aplicación web (optimizada para celular) para registrar entradas y salidas del personal de una obra.
**Streamlit + SQLite (sin servicios externos) + geolocalización del navegador**, con geocerca validada en el servidor.

```
control_acceso/
├── app.py                      # entrada: rutas  /  (trabajador)  y  /admin
├── views/worker.py             # pantalla del trabajador
├── views/admin.py              # panel de administración
├── frontend/index.html         # componente: PIN + botones + navigator.geolocation (sin build)
├── core/
│   ├── geo.py                  # Haversine y reglas de geocerca/precisión
│   ├── attendance.py           # flujo de validación y registro (sin dependencias de UI)
│   ├── security.py             # hash de PIN (PBKDF2+pepper), contraseñas (scrypt), PIN aleatorios
│   ├── admin_auth.py           # login de admin, bloqueo por intentos, caducidad de sesión
│   ├── sqlite_repository.py    # acceso a datos (SQLite) y copias de seguridad
│   ├── repository.py           # excepciones y contrato del repositorio
│   ├── workers.py / exports.py / timeutil.py / config.py / services.py / geo_component.py
├── scripts/create_admin.py     # crea el primer administrador
├── database.sql                # esquema SQLite (se aplica solo al iniciar)
├── tests/                      # pruebas (pytest)
├── requirements.txt, requirements-dev.txt
└── .streamlit/config.toml, .streamlit/secrets.toml.example
```

## Cómo funciona (y sus límites)

1. El trabajador escribe su **PIN** y toca **REGISTRAR ENTRADA/SALIDA**.
2. Dentro del navegador, `frontend/index.html` llama a `navigator.geolocation` (el permiso se pide **solo en ese momento**).
   Python **no** accede al GPS: el componente envía latitud, longitud y precisión al servidor de Streamlit.
   El componente espera hasta ~25 s a que el GPS alcance la precisión exigida; si no, entrega la mejor lectura y el servidor decide.
3. El servidor valida, en este orden: límite de intentos → PIN → trabajador activo → precisión GPS → **geocerca (Haversine)** →
   registro atómico en la base de datos (transacción `BEGIN IMMEDIATE`). La hora la pone el servidor de BD (UTC) y se muestra en `America/Mexico_City`.
4. Los intentos rechazados (fuera de geocerca, precisión insuficiente, PIN incorrecto, secuencia inválida) van a `audit_logs`
   y **no cuentan como asistencia**.

**Límites que debes conocer**
- Las coordenadas las produce el navegador del teléfono y **pueden falsificarse** (apps de GPS falso, herramientas de desarrollo).
  La geocerca reduce registros accidentales o remotos pero **no es prueba infalible de presencia física**. No se usa la IP como sustituto del GPS.
- Requiere **HTTPS** (Streamlit Community Cloud ya lo ofrece; en local, `localhost` también cuenta como contexto seguro).
- El PIN identifica por sí solo al trabajador (no hay usuario), por eso su hash es **determinista**: PBKDF2-HMAC-SHA256
  (200 000 iteraciones) con un secreto del servidor (`pin_pepper`) como sal. Un volcado de la base de datos **no basta** para probar PIN
  sin ese secreto. A cambio: **si cambias el `pin_pepper`, todos los PIN dejan de funcionar** (habría que restablecerlos).
- Los PIN son de 8 dígitos aleatorios, sin patrones triviales, **únicos** (índice único sobre el hash) y se muestran **una sola vez**.
- Fuerza bruta: límite de PIN fallidos por cliente (huella HMAC de la IP) **y global** en una ventana de 15 min (configurable), más un
  límite por sesión. Detrás de una misma red/NAT los trabajadores comparten IP, por eso existe además el límite global.
  Un atacante puede intentar bloquear el acceso a propósito (compromiso asumido; el administrador puede ajustar los límites).
- Un PIN enviado queda un instante en el estado del componente del servidor; el componente lo borra en cuanto el servidor responde.

## ⚠️ Persistencia de datos (léelo antes de desplegar)
Los datos viven en un archivo SQLite (`data/control_acceso.db`). **Streamlit Community Cloud no tiene disco persistente:
el archivo se borra cuando la app se reinicia, se duerme tras inactividad o se vuelve a desplegar** (se pierden trabajadores,
PIN e historial). Opciones:
- **Prueba / demostración:** Community Cloud sirve, descargando copias con frecuencia (**Configuración → Copia de seguridad**) y
  restaurándolas cuando haga falta. El administrador inicial se recrea solo desde los secretos.
- **Uso real:** hospédala donde exista disco persistente (un VPS, Railway/Render/Fly con volumen, o tu propia PC/servidor con HTTPS)
  y apunta `[database] path` a ese disco.

## Pasos de instalación

### 1. (No hay base de datos externa que crear)
La app crea la base de datos SQLite y aplica `database.sql` sola la primera vez.

### 2. Configurar secretos
```bash
cp .streamlit/secrets.toml.example .streamlit/secrets.toml
python -c "import secrets; print(secrets.token_urlsafe(48))"   # úsalo como pin_pepper
```
Edita `.streamlit/secrets.toml`: el `pin_pepper` y la sección `[admin]` (usuario y contraseña del primer administrador, mín. 12
caracteres con mayúsculas, minúsculas y número). Guarda el `pin_pepper` en un gestor de contraseñas.

### 3. Ejecutar localmente
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```
Trabajadores: <http://localhost:8501> · Administración: <http://localhost:8501/admin>

### 4. Subir a GitHub sin secretos
`.gitignore` ya excluye `.streamlit/secrets.toml` y los archivos `*.db`. Verifica antes de subir:
```bash
git status            # secrets.toml y data/ NO deben aparecer
git add . && git commit -m "Control de acceso" && git push
```

### 5. Publicar en Streamlit Community Cloud
1. <https://share.streamlit.io> → **Create app** → tu repositorio y rama.
2. **Main file path**: `app.py` (o `control_acceso/app.py` si esta carpeta está dentro de un repositorio mayor).
3. **Advanced settings → Secrets**: pega el contenido de tu `secrets.toml` → **Deploy**.

> **Recomendado:** publica esta carpeta como un **repositorio propio**. Streamlit Cloud lee `.streamlit/config.toml` de la raíz del
> repositorio; en un monorepo ese tema no se aplica (la app incluye CSS propio y se ve bien igualmente).

### 6. Primer administrador
Se crea solo al iniciar, con el usuario y contraseña de `[admin]` en los secretos (si todavía no existe ningún administrador).
Alternativa local: `python scripts/create_admin.py miusuario` (o `--reset` para cambiar una contraseña).
Tras 5 fallos la cuenta se bloquea 15 min; la sesión caduca a los 30 min de inactividad y a las 8 h como máximo.
Cambia la contraseña desde **Configuración → Cambiar mi contraseña** (recuerda que si la base se reinicia vacía, vuelve a valer la de los secretos).

### 7. Cargar trabajadores
En `/admin` → **Trabajadores**: alta individual o **carga masiva CSV** (columnas `nombre, empresa, puesto`).
Los PIN se generan automáticamente y se muestran **una sola vez** (con descarga en CSV): entrégalos en privado.
Desde ahí también puedes editar, desactivar/activar y **restablecer PIN** (invalida el anterior).

### 8. Configurar la geocerca
`/admin` → **Configuración**: nombre del proyecto, latitud/longitud del centro (en Google Maps: clic derecho → copiar coordenadas),
radio autorizado (p. ej. 300 m) y precisión GPS máxima aceptable (p. ej. 50 m). Cuanto mayor la tolerancia, menos fiable la verificación.

### 9. Probar desde un celular
1. Abre la URL de tu app en el teléfono (HTTPS). El estado del GPS debe decir **Disponible**.
2. Con un PIN de prueba, toca **REGISTRAR ENTRADA** y acepta el permiso de ubicación. Debe confirmar con la hora local.
3. Prueba además: salida; segunda entrada seguida (debe rechazarse); PIN erróneo; negar el permiso; y, estando lejos de la obra, el mensaje
   «Registro rechazado. Te encontrás fuera del área autorizada del proyecto.»
4. En `/admin` revisa el Dashboard, el Historial y, en «Auditoría», los intentos rechazados.
Si el permiso de ubicación quedó bloqueado: candado junto a la dirección → Permisos → Ubicación → Permitir.

## Consistencia, duplicados y privacidad
- **Sin entradas dobles / salidas sin entrada**: cada registro se hace dentro de una transacción `BEGIN IMMEDIATE` de SQLite que serializa a los escritores y
  verifica la secuencia, así que ni dos peticiones simultáneas pueden saltarse la regla. Los turnos que cruzan la medianoche funcionan porque la regla no depende de la fecha.
- **Doble clic / reintentos**: cada pulsación genera un `request_id` único (índice único en la BD); repetirlo devuelve el mismo registro. Los botones se bloquean hasta recibir respuesta.
- **Asistencia inmutable**: no se puede editar ni borrar desde la aplicación. Un turno olvidado se cierra desde **Asistencia → Entradas sin salida** (queda marcado «Cierre manual» y auditado).
- **Minimización**: en auditoría las coordenadas de rechazos se guardan redondeadas (~110 m); la IP no se guarda (solo una huella HMAC);
  **Configuración → Purgar coordenadas antiguas** elimina las coordenadas de registros con más de N días conservando fecha, hora y estado.
- Exportación a CSV/Excel neutraliza celdas que empiezan por `= + - @` (inyección de fórmulas).

## Pruebas
```bash
pip install -r requirements-dev.txt
python -m pytest -q
```
Cubren: Haversine y geocerca (dentro/fuera/borde/precisión/valores inválidos), hash y generación de PIN, bloqueo por fuerza bruta, flujo
entrada/salida (duplicados, idempotencia, errores GPS, caída de BD), login de admin y caducidad de sesión, exportaciones y zona horaria.

### Qué se probó realmente y qué no
Probado en el entorno de desarrollo:
- ✅ Pruebas unitarias (pytest), incluido el repositorio SQLite real: secuencia entrada/salida, idempotencia, inmutabilidad,
  purga, copias de seguridad y **12 registros simultáneos (hilos) del mismo trabajador → 1 aceptado y 11 rechazados**.
- ✅ La app real de Streamlit + SQLite en Chromium con GPS simulado: administrador creado desde secretos, alta de trabajador
  desde el panel, y entrada / entrada duplicada / salida desde la pantalla del trabajador; además permiso denegado, precisión mala,
  fuera de geocerca y PIN erróneo.

**No** probado (requiere tus dispositivos o cuentas): despliegue en Streamlit Community Cloud, GPS real en teléfonos
(iOS Safari / Android Chrome), y que Community Cloud envíe `X-Forwarded-For` (si no, el límite por cliente se aplica por sesión y
sigue el límite global). Haz la prueba del paso 9 antes de usarlo en producción.
