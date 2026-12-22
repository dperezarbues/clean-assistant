# -*- coding: utf-8 -*-
"""Lista de obstáculos al volver a la base (backend/ai_autolist.py, pref ai_autolist_on_dock) y las
opciones avanzadas de Ajustes (robot_notices, ai_objects_mqtt, live_trail, frame_capture, fast_pose):
endpoints, persistencia en prefs.json y /api/info."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["MQTT_HOST"] = ""
os.environ.pop("CA_ROBOT_NOTICES", None)
os.environ.pop("CA_FRAME_CAPTURE", None)
from backend import ai_autolist as AL

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

# ---- disparador (unidad) ----
def run(seq, settle=10.0):
    """seq = [(estado, t)]; devuelve los t en los que dispara."""
    tr = AL.AutoListTrigger(settle_s=settle)
    return [t for st, t in seq if tr.update(st, t)]

check(run([("docked", 0), ("docked", 30), ("charging", 60)]) == [], "sin limpieza no dispara")
check(run([("idle", 0), ("returning", 5), ("docked", 10), ("docked", 40)]) == [], "volver sin limpiar no dispara")
check(run([("cleaning", 0), ("cleaning", 100)]) == [], "nunca mientras limpia")
check(run([("cleaning", 0), ("returning", 50), ("docked", 60), ("docked", 65), ("docked", 70), ("docked", 72),
           ("charging", 200)]) == [70], "una vez, tras el asentamiento")
check(run([("cleaning", 0), ("charging", 10), ("charging", 25)]) == [25], "charging también cuenta")
check(run([("cleaning", 0), ("paused", 10), ("idle", 20), ("idle", 60)]) == [], "pausado/idle no disparan")
# rebote: acopla un instante y sale a seguir limpiando -> no dispara hasta el acople definitivo
check(run([("cleaning", 0), ("docked", 10), ("cleaning", 15), ("returning", 90), ("docked", 100),
           ("docked", 111)]) == [111], "rebote en la base")
# acopla, sale (idle) y vuelve: el reloj de asentamiento se reinicia
check(run([("cleaning", 0), ("docked", 10), ("idle", 15), ("docked", 18), ("docked", 25), ("docked", 28)]) == [28])
# dos limpiezas -> dos disparos
check(run([("cleaning", 0), ("docked", 10), ("docked", 20), ("cleaning", 30), ("docked", 40),
           ("docked", 55)]) == [20, 55], "una por limpieza")
check(run([("cleaning", 0), ("docked", 1)], settle=0) == [1])

# ---- app ----
from fastapi.testclient import TestClient
from backend import app as A
from conga_core import robot as R

cl = TestClient(A.app)               # sin 'with': no arranca el robot ni el lifespan
mock = A.robot
check(not AL.supported(mock), "MockRobot no lo soporta")
check(A._ui_prefs["ai_autolist_on_dock"] is False, "OFF por defecto")
info = cl.get("/api/info").json()
check(info["ai_autolist_on_dock"] is False and info["ai_objects_supported"] is False, info)
check(cl.post("/api/prefs/ai_autolist_on_dock", json={"value": True}).json() == {"ok": False, "error": "unsupported"})
check(A._ui_prefs["ai_autolist_on_dock"] is False)
mock.state.state = "cleaning"; check(A._ai_autolist_tick(now=0) is False)
mock.state.state = "docked"; check(A._ai_autolist_tick(now=100) is False, "no soportado: nunca pide")


class Cfg:
    configured = True; cloud_ip = ""; cloud_port = 0; did = 1; sn = "s"; mac = "m"; userid = "u"
    jwt = "j"; factory_id = "f"; project_type = "p"
    def __getattr__(self, k): return ""

rob = R.RealRobot(Cfg(), logger=lambda *a: None)
sent = []
rob.command = lambda c: sent.append(c) or {"result": 0}
A.robot = rob
A._ai_autolist = AL.AutoListTrigger()
check(AL.supported(rob))

info = cl.get("/api/info").json()
for k in ("robot_notices_supported", "frame_capture_supported", "fast_pose_supported", "ai_objects_supported"):
    check(info[k] is True, k)
check(info["robot_notices"] is False and info["ai_objects_mqtt"] is False and info["live_trail_mqtt"] is False
      and info["frame_capture"] is False and info["fast_pose"] is True and info["ai_autolist_on_dock"] is False, info)

def mark_sent():
    return [c for c in sent if c.get("control") == "get_mark_ai_thing"]

# pref OFF: el ciclo limpieza -> base NO pide nada
def cycle(t0):
    out = []
    for st, dt in (("cleaning", 0), ("cleaning", 2), ("returning", 4), ("docked", 6), ("docked", 8),
                   ("docked", 18), ("docked", 20), ("charging", 60)):
        rob.state.state = st
        if A._ai_autolist_tick(now=t0 + dt):
            out.append(dt)
    return out

check(cycle(0) == [] and mark_sent() == [], "OFF: no envía")

r = cl.post("/api/prefs/ai_autolist_on_dock", json={"value": True}).json()
check(r == {"ok": True, "ai_autolist_on_dock": True}, r)
check(cycle(1000) == [18] and len(mark_sent()) == 1, sent)
check(mark_sent()[0] == {"control": "get_mark_ai_thing", "userid": 0})
# sigue en la base: no repite
for t in range(1100, 1200, 2):
    rob.state.state = "charging"; A._ai_autolist_tick(now=t)
check(len(mark_sent()) == 1, "una vez por limpieza")
# mientras limpia, nunca
for t in range(1200, 1300, 2):
    rob.state.state = "cleaning"; A._ai_autolist_tick(now=t)
check(len(mark_sent()) == 1, "nunca mientras limpia")
# otra limpieza -> otra petición
check(cycle(2000) == [18] and len(mark_sent()) == 2)
# un fallo del envío no rompe el bucle
def boom(c): raise RuntimeError("sin conexión")
rob.command = boom
check(cycle(3000) == [18])
rob.command = lambda c: sent.append(c) or {"result": 0}

# ---- opciones avanzadas: POST {"value": v} y persistencia ----
r = cl.post("/api/prefs/robot_notices", json={"value": True}).json()
check(r == {"ok": True, "robot_notices": True} and rob.notices.enabled is True, r)
r = cl.post("/api/prefs/ai_objects_mqtt", json={"value": True}).json()
check(r == {"ok": True, "ai_objects_mqtt": True}, r)
r = cl.post("/api/prefs/live_trail", json={"value": True}).json()
check(r["ok"] is True and A._ui_prefs["live_trail_mqtt"] is True, r)
r = cl.post("/api/prefs/frame_capture", json={"value": True}).json()
check(r == {"ok": True, "frame_capture": True} and rob.framecap.enabled is True, r)
r = cl.post("/api/prefs/fast_pose", json={"value": False}).json()
check(r == {"ok": True, "fast_pose": False} and rob.fast_pose is False, r)

info = cl.get("/api/info").json()
check(info["robot_notices"] and info["ai_objects_mqtt"] and info["live_trail_mqtt"] and info["frame_capture"]
      and info["fast_pose"] is False and info["ai_autolist_on_dock"], info)

with open(A.PREFS_PATH, encoding="utf-8") as f:
    saved = json.load(f)
for k, v in (("robot_notices", True), ("ai_objects_mqtt", True), ("live_trail_mqtt", True),
             ("frame_capture", True), ("fast_pose", False), ("ai_autolist_on_dock", True)):
    check(saved.get(k) is v, (k, saved.get(k)))

# recarga desde disco (como al reiniciar)
for k in ("robot_notices", "ai_objects_mqtt", "live_trail_mqtt", "frame_capture", "ai_autolist_on_dock"):
    A._ui_prefs[k] = False
A._ui_prefs["fast_pose"] = True
A._load_prefs()
check(A._ui_prefs["ai_autolist_on_dock"] is True and A._ui_prefs["robot_notices"] is True
      and A._ui_prefs["fast_pose"] is False and A._ui_prefs["frame_capture"] is True)

# y se apagan igual
check(cl.post("/api/prefs/ai_autolist_on_dock", json={"value": False}).json()["ai_autolist_on_dock"] is False)
check(cl.post("/api/prefs/robot_notices", json={"value": False}).json()["robot_notices"] is False
      and rob.notices.enabled is False)
n = len(mark_sent())
check(cycle(4000) == [] and len(mark_sent()) == n, "apagado: no envía")

# prefs.json antiguo sin la clave -> OFF
with open(A.PREFS_PATH, "w", encoding="utf-8") as f:
    json.dump({"robot_notices": True}, f)
A._ui_prefs["ai_autolist_on_dock"] = True
A._load_prefs()
check(A._ui_prefs["ai_autolist_on_dock"] is False)

# ---- la interfaz tiene los interruptores ----
html = open(os.path.join(ROOT, "backend", "static", "index.html"), encoding="utf-8").read()
for tid, ep in (("robotNoticesTog", "robot_notices"), ("aiAutolistTog", "ai_autolist_on_dock"),
                ("aiMqttTog", "ai_objects_mqtt"), ("liveTrailTog", "live_trail"),
                ("fastPoseTog", "fast_pose"), ("frameCaptureTog", "frame_capture")):
    check('id="%s"' % tid in html and "'%s'" % tid in html and "'%s'" % ep in html, tid)

print(f"test_ai_autolist: {ok} OK")
