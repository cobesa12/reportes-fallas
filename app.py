import os, sqlite3, time, uuid, threading, urllib.parse, urllib.request, json, base64
from datetime import datetime
from functools import wraps
from flask import Flask, g, jsonify, request, session, send_from_directory, render_template

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "reportes.db")
UP = os.path.join(BASE, "uploads")
os.makedirs(UP, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "cambia-esta-clave-larga")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
app.config["PERMANENT_SESSION_LIFETIME"] = 60 * 60 * 24 * 30
TECH_PASS = os.environ.get("TECNICO_PASSWORD", "tecnico123")
WA_PHONE = os.environ.get("WHATSAPP_PHONE", "")    # ej. +50688887777
WA_KEY = os.environ.get("WHATSAPP_APIKEY", "")     # clave que da CallMeBot
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:admin@example.com")

# Si no hay variables de entorno, usa los archivos que crea generar_vapid.py
_pem = os.path.join(BASE, "vapid_private.pem")
_pub = os.path.join(BASE, "vapid_public.txt")
if not VAPID_PRIVATE_KEY and os.path.isfile(_pem):
    VAPID_PRIVATE_KEY = _pem
if not VAPID_PUBLIC_KEY and os.path.isfile(_pub):
    with open(_pub, encoding="utf-8") as _f:
        VAPID_PUBLIC_KEY = _f.read().strip()


def _destinos():
    """Lista de (telefono, apikey). WHATSAPP_DESTINOS="+506111:clave1,+506222:clave2" (o las 2 variables de una persona)."""
    d = []
    for par in os.environ.get("WHATSAPP_DESTINOS", "").split(","):
        if ":" in par:
            p, k = par.strip().split(":", 1)
            if p.strip() and k.strip():
                d.append((p.strip(), k.strip()))
    if WA_PHONE and WA_KEY and (WA_PHONE, WA_KEY) not in d:
        d.append((WA_PHONE, WA_KEY))
    return d


def avisar_whatsapp(texto):
    """Manda el aviso por CallMeBot a cada persona de la lista. Sin configurar, no hace nada."""
    destinos = _destinos()
    if not destinos:
        return

    def _enviar():
        for tel, key in destinos:
            try:
                q = urllib.parse.urlencode({"phone": tel, "text": texto, "apikey": key})
                urllib.request.urlopen("https://api.callmebot.com/whatsapp.php?" + q, timeout=15).read()
            except Exception as e:
                print("No se pudo enviar el aviso de WhatsApp a", tel, ":", e)
            time.sleep(1)
    threading.Thread(target=_enviar, daemon=True).start()


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    d = g.pop("db", None)
    if d:
        d.close()


def init_db():
    with sqlite3.connect(DB) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS fallas(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            equipo TEXT NOT NULL, reporte TEXT NOT NULL, reportado_por TEXT,
            hora_llamada TEXT, tiempo_estimado TEXT, duracion_parada INTEGER,
            descripcion_tecnica TEXT, foto TEXT, estado TEXT DEFAULT 'abierta',
            tecnico TEXT, creado TEXT, cerrado TEXT)""")
        # Tabla adicional: no altera ni elimina los reportes existentes.
        c.execute("""CREATE TABLE IF NOT EXISTS notificaciones(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            falla_id INTEGER NOT NULL,
            tipo TEXT NOT NULL,
            titulo TEXT NOT NULL,
            mensaje TEXT NOT NULL,
            creado TEXT NOT NULL,
            whatsapp_estado TEXT NOT NULL DEFAULT 'No configurado',
            whatsapp_detalle TEXT,
            FOREIGN KEY(falla_id) REFERENCES fallas(id))""")
        # Suscripciones Web Push: tabla independiente; no modifica fallas existentes.
        c.execute("""CREATE TABLE IF NOT EXISTS push_subscriptions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            endpoint TEXT NOT NULL UNIQUE,
            subscription_json TEXT NOT NULL,
            creado TEXT NOT NULL)""")


def enviar_push(titulo, mensaje):
    """Envía Web Push a los celulares suscritos. Devuelve un resumen para diagnóstico."""
    r = {"configurado": bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY), "suscripciones": 0,
         "enviados": 0, "errores": []}
    if not r["configurado"]:
        print("Web Push: faltan las claves VAPID (ejecuta generar_vapid.py)")
        return r
    with sqlite3.connect(DB) as c:
        subs = c.execute("SELECT id, subscription_json FROM push_subscriptions").fetchall()
    r["suscripciones"] = len(subs)
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        r["errores"].append("pywebpush no está instalado (pip install -r requirements.txt)")
        print("Web Push:", r["errores"][-1])
        return r
    payload = json.dumps({"title": titulo, "body": mensaje, "url": "/"})
    for sid, raw in subs:
        try:
            webpush(subscription_info=json.loads(raw), data=payload,
                    vapid_private_key=VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": VAPID_SUBJECT}, ttl=86400)
            r["enviados"] += 1
        except WebPushException as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            r["errores"].append(f"sub {sid}: {status or e}")
            print("Error Web Push:", status or str(e))
            if status in (404, 410):
                with sqlite3.connect(DB) as c:
                    c.execute("DELETE FROM push_subscriptions WHERE id=?", (sid,))
        except Exception as e:
            r["errores"].append(f"sub {sid}: {e}")
            print("Error Web Push:", e)
    print(f"Web Push: {r['enviados']}/{r['suscripciones']} enviados")
    return r


def registrar_notificacion(falla_id, tipo, titulo, mensaje, enviar_wa=True):
    """Guarda el aviso interno y, si hay destinos configurados, intenta WhatsApp."""
    creado = datetime.now().isoformat(timespec="minutes")
    destinos = _destinos()
    estado = "Pendiente" if enviar_wa and destinos else ("No configurado" if enviar_wa else "No solicitado")
    with sqlite3.connect(DB) as c:
        cur = c.execute(
            "INSERT INTO notificaciones(falla_id,tipo,titulo,mensaje,creado,whatsapp_estado) VALUES(?,?,?,?,?,?)",
            (falla_id, tipo, titulo, mensaje, creado, estado))
        nid = cur.lastrowid
    if enviar_wa and destinos:
        def _enviar():
            errores = []
            for tel, key in destinos:
                try:
                    q = urllib.parse.urlencode({"phone": tel, "text": mensaje, "apikey": key})
                    with urllib.request.urlopen("https://api.callmebot.com/whatsapp.php?" + q, timeout=15) as r:
                        r.read()
                except Exception as e:
                    errores.append(f"{tel}: {e}")
                time.sleep(1)
            estado_final = "Enviado" if not errores else "Error"
            detalle = "; ".join(errores) if errores else ""
            with sqlite3.connect(DB) as c:
                c.execute("UPDATE notificaciones SET whatsapp_estado=?, whatsapp_detalle=? WHERE id=?",
                          (estado_final, detalle, nid))
        threading.Thread(target=_enviar, daemon=True).start()
    threading.Thread(target=enviar_push, args=(titulo, mensaje), daemon=True).start()
    return nid


def mensaje_llamada(f):
    msg = f"Nueva falla F-{f['id']:04d}"
    if f.get("equipo"):
        msg += f" - {f['equipo']}"
    msg += f"\n{f.get('reporte','')}\nLlamada: {(f.get('hora_llamada') or '').replace('T',' ')}"
    if f.get("tiempo_estimado"):
        msg += f"\nTiempo estimado: {f['tiempo_estimado']}"
    return msg


def mensaje_cierre(f):
    msg = f"Cierre técnico F-{f['id']:04d}"
    if f.get("equipo"):
        msg += f" - {f['equipo']}"
    msg += f"\nFalla: {f.get('reporte','')}"
    msg += f"\nDuración de parada: {f.get('duracion_parada')} horas"
    msg += f"\nDescripción técnica: {f.get('descripcion_tecnica') or 'Sin descripción'}"
    msg += f"\nTécnico: {f.get('tecnico') or 'No indicado'}"
    if f.get("foto"):
        msg += "\nFotografía adjunta en el informe de la aplicación."
    return msg


def tecnico_requerido(f):
    @wraps(f)
    def w(*a, **k):
        if session.get("rol") != "tecnico":
            return jsonify(error="Solo técnicos"), 403
        return f(*a, **k)
    return w


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/me")
def me():
    return jsonify(nombre=session.get("nombre"), rol=session.get("rol"))


@app.route("/api/login", methods=["POST"])
def login():
    d = request.get_json(force=True)
    nombre = (d.get("nombre") or "").strip()
    if not nombre:
        return jsonify(error="Escribe tu nombre"), 400
    if d.get("password") != TECH_PASS:
        return jsonify(error="Contraseña incorrecta"), 401
    session.permanent = True
    session["nombre"], session["rol"] = nombre, "tecnico"
    return jsonify(ok=True)


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify(ok=True)


def guardar_foto(img):
    if not img or not img.filename:
        return None
    ext = os.path.splitext(img.filename)[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".heic"):
        ext = ".jpg"
    n = uuid.uuid4().hex + ext
    img.save(os.path.join(UP, n))
    return n


@app.route("/api/fallas")
@tecnico_requerido
def listar():
    rows = db().execute("SELECT * FROM fallas ORDER BY id DESC").fetchall()
    return jsonify([dict(r) for r in rows])


# REPORTE 1 - Llamada técnica (operador o técnico): hora de llamada, reporte, tiempo estimado
@app.route("/api/fallas", methods=["POST"])
def crear():
    if not session.get("nombre"):
        return jsonify(error="Inicia sesión"), 401
    f = request.form
    if not f.get("reporte", "").strip():
        return jsonify(error="Escribe el reporte de la falla"), 400
    now = datetime.now().isoformat(timespec="minutes")
    hora = f.get("hora_llamada") or now
    cur = db().execute(
        "INSERT INTO fallas(equipo,reporte,reportado_por,hora_llamada,tiempo_estimado,creado) VALUES(?,?,?,?,?,?)",
        (f.get("equipo", "").strip(), f["reporte"].strip(), session["nombre"],
         hora, f.get("tiempo_estimado", "").strip(), now))
    db().commit()
    falla = db().execute("SELECT * FROM fallas WHERE id=?", (cur.lastrowid,)).fetchone()
    msg = mensaje_llamada(dict(falla))
    registrar_notificacion(cur.lastrowid, "llamada", f"Nueva llamada F-{cur.lastrowid:04d}", msg)
    return jsonify(ok=True, id=cur.lastrowid)


# REPORTE 2 - Cierre técnico (solo técnico): duración de la parada, descripción técnica, fotografía
@app.route("/api/fallas/<int:i>", methods=["PATCH"])
@tecnico_requerido
def actualizar(i):
    d = request.form
    anterior = db().execute("SELECT * FROM fallas WHERE id=?", (i,)).fetchone()
    if not anterior:
        return jsonify(error="No existe el reporte"), 404
    estado_anterior = anterior["estado"]
    campos = {}
    if d.get("estado"):
        if d["estado"] not in ("abierta", "en_proceso", "resuelta"):
            return jsonify(error="Estado inválido"), 400
        campos["estado"] = d["estado"]
        campos["cerrado"] = datetime.now().isoformat(timespec="minutes") if d["estado"] == "resuelta" else None
    if "duracion_parada" in d:
        try:
            campos["duracion_parada"] = float(d["duracion_parada"]) if d["duracion_parada"] != "" else None
        except ValueError:
            return jsonify(error="La duración debe ser un número de horas"), 400
    if "descripcion_tecnica" in d:
        campos["descripcion_tecnica"] = d["descripcion_tecnica"].strip()
    foto = guardar_foto(request.files.get("foto"))
    if foto:
        campos["foto"] = foto
    campos["tecnico"] = session["nombre"]
    sets = ",".join(f"{k}=?" for k in campos)
    db().execute(f"UPDATE fallas SET {sets} WHERE id=?", (*campos.values(), i))
    db().commit()
    actual = db().execute("SELECT * FROM fallas WHERE id=?", (i,)).fetchone()
    if actual and actual["estado"] == "resuelta" and estado_anterior != "resuelta":
        msg = mensaje_cierre(dict(actual))
        registrar_notificacion(i, "cierre", f"Cierre técnico F-{i:04d}", msg)
    return jsonify(ok=True)


@app.route("/api/push/public-key")
@tecnico_requerido
def push_public_key():
    if not VAPID_PUBLIC_KEY:
        return jsonify(error="Web Push todavía no está configurado en el servidor"), 503
    return jsonify(publicKey=VAPID_PUBLIC_KEY)


@app.route("/api/push/estado")
@tecnico_requerido
def push_estado():
    with sqlite3.connect(DB) as c:
        n = c.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]
    return jsonify(configurado=bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY), suscripciones=n)


@app.route("/api/push/test", methods=["POST"])
@tecnico_requerido
def push_test():
    r = enviar_push("Prueba de notificación", "Si ves esto, las notificaciones funcionan.")
    if not r["configurado"]:
        return jsonify(error="Faltan las claves VAPID en el servidor (ejecuta generar_vapid.py)"), 503
    if r["suscripciones"] == 0:
        return jsonify(error="Ningún celular está suscrito. Toca «Activar notificaciones» primero."), 400
    if r["enviados"] == 0:
        return jsonify(error="No se pudo enviar: " + "; ".join(r["errores"])), 502
    return jsonify(ok=True, enviados=r["enviados"], suscripciones=r["suscripciones"], errores=r["errores"])


@app.route("/api/push/subscribe", methods=["POST"])
@tecnico_requerido
def push_subscribe():
    data = request.get_json(silent=True) or {}
    sub = data.get("subscription")
    if not isinstance(sub, dict) or not sub.get("endpoint") or not sub.get("keys"):
        return jsonify(error="Suscripción inválida"), 400
    with sqlite3.connect(DB) as c:
        c.execute("INSERT INTO push_subscriptions(endpoint,subscription_json,creado) VALUES(?,?,?) "
                  "ON CONFLICT(endpoint) DO UPDATE SET subscription_json=excluded.subscription_json",
                  (sub["endpoint"], json.dumps(sub), datetime.now().isoformat(timespec="minutes")))
    return jsonify(ok=True)


@app.route("/api/push/unsubscribe", methods=["POST"])
@tecnico_requerido
def push_unsubscribe():
    data = request.get_json(silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    if endpoint:
        with sqlite3.connect(DB) as c:
            c.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
    return jsonify(ok=True)


@app.route("/api/notificaciones")
@tecnico_requerido
def listar_notificaciones():
    rows = db().execute("SELECT * FROM notificaciones ORDER BY id DESC LIMIT 100").fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/fallas/<int:i>/notificar", methods=["POST"])
@tecnico_requerido
def reenviar_notificacion(i):
    tipo = (request.get_json(silent=True) or {}).get("tipo", "")
    falla = db().execute("SELECT * FROM fallas WHERE id=?", (i,)).fetchone()
    if not falla:
        return jsonify(error="No existe el reporte"), 404
    if tipo == "llamada":
        msg = mensaje_llamada(dict(falla))
        titulo = f"Reenvío de llamada F-{i:04d}"
    elif tipo == "cierre":
        if falla["estado"] != "resuelta":
            return jsonify(error="El reporte todavía no está cerrado"), 400
        msg = mensaje_cierre(dict(falla))
        titulo = f"Reenvío de cierre F-{i:04d}"
    else:
        return jsonify(error="Tipo de notificación inválido"), 400
    registrar_notificacion(i, tipo, titulo, msg)
    return jsonify(ok=True, mensaje="Notificación registrada. Revisa el historial para ver el estado de WhatsApp.")


@app.route("/api/fallas/<int:i>", methods=["DELETE"])
@tecnico_requerido
def borrar(i):
    db().execute("DELETE FROM fallas WHERE id=?", (i,))
    db().commit()
    return jsonify(ok=True)


@app.route("/fotos/<path:n>")
@tecnico_requerido
def fotos(n):
    return send_from_directory(UP, n)


@app.route("/informe/<int:i>")
@tecnico_requerido
def informe(i):
    f = db().execute("SELECT * FROM fallas WHERE id=?", (i,)).fetchone()
    if not f:
        return "No existe", 404
    return render_template("informe.html", f=dict(f), auto=request.args.get("pdf") == "1")


@app.route("/sw.js")
def sw():
    return send_from_directory(os.path.join(BASE, "static"), "sw.js", mimetype="application/javascript")


init_db()

if __name__ == "__main__":
    from waitress import serve
    port = int(os.environ.get("PORT", 8000))
    print("Web Push:", "ACTIVO (claves VAPID cargadas)" if (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
          else "SIN CONFIGURAR (ejecuta generar_vapid.py)")
    print(f"Servidor en http://0.0.0.0:{port}")
    serve(app, host="0.0.0.0", port=port)
