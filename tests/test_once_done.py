# -*- coding: utf-8 -*-
"""«Una vez» terminados: detectar hecho (orden del robot con enable 0), perdido, limpiar y autolimpieza."""
import datetime, os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["TZ"] = "UTC"
time.tzset()
from backend import schedules as S

D = datetime.datetime
def ts(*a): return D(*a).timestamp()
ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

rooms = [{"room": 17, "fan": "Turbo", "water": "Off", "mop": "Off"}]
def once(pid, oid, date, tm="10:30", **kw):
    return {"id": pid, "name": pid, "time": tm, "date": date, "days": ["sab"], "once": True, "enable": True,
            "rooms": rooms, "orderid": oid, "mapid": 7, **kw}
weekly = {"id": "w", "name": "w", "time": "09:00", "days": ["sab"], "rooms": rooms, "orderid": 99, "mapid": 7, "enable": True}
NOW = ts(2026, 12, 20, 12, 0)                      # domingo 12:00
p = once("a", 1001, "2026-12-20")                  # hoy 10:30 -> ya pasó

# ---------- detección de hecho ----------
check(S.detect_once_done([p], [{"orderid": 1001, "enable": 0, "repeat": 0}], NOW) == [("a", "done")])
check(S.detect_once_done([p], [{"orderid": 1001, "enable": 1}], NOW) == [], "reactivada por el usuario: no")
check(S.detect_once_done([p], [], NOW) == [], "lista vacía: nada")
check(S.detect_once_done([p], [{"orderid": 555, "enable": 0}], NOW) == [], "lista parcial sin el plan: nada")
check(S.detect_once_done([weekly], [{"orderid": 99, "enable": 0}], NOW) == [], "semanal nunca")
check(S.detect_once_done([{**p, "enable": False}], [{"orderid": 1001, "enable": 0}], NOW) == [], "desactivado a mano")
check(S.detect_once_done([{**p, "last_run": {"ts": 1, "status": "done"}}], [{"orderid": 1001, "enable": 0}], NOW) == [])
fut = once("f", 1002, "2026-12-21")                # mañana: la lista del robot va por detrás -> no
check(S.detect_once_done([fut], [{"orderid": 1002, "enable": 0}], NOW) == [])
# pre-arranque del robot ~5 min antes: ya cuenta
check(S.detect_once_done([once("e", 1003, "2026-12-20", "12:04")], [{"orderid": 1003, "enable": 0}], NOW) == [("e", "done")])
# plan sin orderid: se casa por el id derivado
from conga_core import commands as cmd
q = once("noid", None, "2026-12-20"); q.pop("orderid")
check(S.detect_once_done([q], [{"orderid": cmd._order_id(q), "enable": 0}], NOW) == [("noid", "done")])
# exec ca (no nativo): no se mira la orden del robot
ca = once("ca", 1004, "2026-12-20", steps=[{"target": {"type": "zones", "zones": [1]}}])
check(S.detect_once_done([ca], [{"orderid": 1004, "enable": 0}], NOW) == [])

# ---------- perdido ----------
check(S.detect_once_missed([p], NOW) == [("a", "missed")])
check(S.detect_once_missed([once("r", 1, "2026-12-20", "11:50")], NOW) == [], "dentro de la gracia")
check(S.detect_once_missed([once("r", 1, "2026-12-21")], NOW) == [], "futuro")
check(S.detect_once_missed([weekly], NOW) == [])
check(S.detect_once_missed([p], NOW, busy_ids={"a"}) == [], "en ejecución")
check(S.detect_once_missed([{**p, "last_run": {"ts": 1, "status": "done"}}], NOW) == [])
check(S.detect_once_missed([{**p, "enable": False}], NOW) == [])

# ---------- terminado / autolimpieza ----------
d = {**p, "enable": False, "last_run": {"ts": NOW - 3 * 86400, "status": "done"}}
check(S.is_finished(d) and not S.is_finished(p) and not S.is_finished(weekly))
check(S.autoclean_ids([d], 0, NOW) == [] and S.autoclean_ids([d], None, NOW) == [], "0 = apagado")
check(S.autoclean_ids([d], 2, NOW) == ["a"])
check(S.autoclean_ids([d], 3, NOW) == [], "justo en el umbral: aún no")
check(S.autoclean_ids([d], 4, NOW) == [])
check(S.autoclean_ids([p, weekly], 1, NOW) == [], "solo terminados")
check(S.autoclean_ids([d], "x", NOW) == [])

# ---------- integración con app.py (MockRobot) ----------
TMP = tempfile.mkdtemp()
os.environ.update({"CONGA_MODE": "mock", "DATA_DIR": TMP, "MQTT_HOST": ""})
os.chdir(TMP)
import backend.app as A
from fastapi.testclient import TestClient
c = TestClient(A.app)
sent = []
_orig = A.robot.command
A.robot.command = lambda control: (sent.append(control), _orig(control))[1]
mid = A._active_map()
today = datetime.date.today()
yday = (today - datetime.timedelta(days=1)).isoformat()
def add(pl):
    pl = {**pl, "mapid": mid}
    A.schedules.upsert(pl)
    return pl
def get(pid): return next((x for x in A.schedules.plans if x["id"] == pid), None)

nat = add(once("nat", 1712300001, yday))
miss = add(once("miss", 1712300002, yday))
check(A.schedules.is_native(get("nat")))
A.robot.orders = [{"orderid": 1712300001, "enable": 0, "repeat": 0, "mapid": mid}]
check(A._once_housekeeping() is True)
check(get("nat")["last_run"]["status"] == "done" and get("nat")["enable"] is False)
check(get("miss")["last_run"]["status"] == "missed", "ausente de la lista del robot y fecha pasada: perdido")
check(any(x.get("control") == "deleteOrder6090" for x in sent), "el perdido se borra del robot (no repetirlo la semana siguiente)")

# lista de órdenes vacía: un nativo no se da por perdido (no sabemos qué hizo el robot)
sent.clear()
unk = add(once("unk", 1712300003, yday))
A.robot.orders = []
A._once_housekeeping()
check(get("unk").get("last_run") is None)
A.robot.orders = [{"orderid": 1712300003, "enable": 1, "mapid": mid}]
A._once_housekeeping()
check(get("unk")["last_run"]["status"] == "missed")

# reconcile no vuelve a subir los terminados
sent.clear()
A.robot.orders = [{"orderid": 777, "enable": 1, "mapid": mid, "repeat": 1, "weekday": 1, "day_time": 60}]
A._reconcile_schedules()
check(not [x for x in sent if x.get("control") == "setOrder6090" and x["order"]["orderid"] in (1712300001, 1712300002, 1712300003)])

# toggle de un terminado: rechazado
r = c.post("/api/schedules/toggle", json={"id": "nat", "enable": True})
check(r.status_code == 400 and get("nat")["enable"] is False)

# clear_done: borra solo terminados; el nativo con orden aún en el robot también se borra de allí
live = add(once("live", 1712300009, (today + datetime.timedelta(days=2)).isoformat()))
wk = add(dict(weekly, id="wk", orderid=1712300010))
A.robot.orders = [{"orderid": 1712300001, "enable": 0, "mapid": mid}]
sent.clear()
r = c.post("/api/schedules/clear_done")
check(r.status_code == 200 and r.json()["removed"] == 3, r.text)
check(get("nat") is None and get("miss") is None and get("unk") is None)
check(get("live") and get("wk"), "pendientes y semanales intactos")
dels = [x["orderid"] for x in sent if x.get("control") == "deleteOrder6090"]
check(dels == [1712300001], dels)          # solo el que seguía en el robot
check(c.post("/api/schedules/clear_done").json()["removed"] == 0)

# autolimpieza (pref): 0 no borra; N borra pasados N días
done = add(once("old", 1712300011, yday, enable=False, last_run={"ts": time.time() - 5 * 86400, "status": "done"}))
new = add(once("new", 1712300012, yday, enable=False, last_run={"ts": time.time() - 3600, "status": "done"}))
check(A._ui_prefs["once_autoclean_days"] == 0)
A._once_housekeeping(check_done=False)
check(get("old") and get("new"), "0 = nunca")
r = c.post("/api/prefs/once_autoclean_days", json={"value": 3})
check(r.json()["once_autoclean_days"] == 3 and get("old") is None and get("new"))
check(c.get("/api/info").json()["once_autoclean_days"] == 3)
check(c.post("/api/prefs/once_autoclean_days", json={"value": -5}).json()["once_autoclean_days"] == 0)

# reprogramar un terminado lo rearma; editar sin cambiar fecha/hora no
fin = get("new")
tomorrow = today + datetime.timedelta(days=1)
r = c.post("/api/schedules/save", json={"plan": {**fin, "date": tomorrow.isoformat(), "days": [cmd.day_key(tomorrow)]}})
check(r.status_code == 200 and get("new")["enable"] is True and "last_run" not in get("new"), r.text)

# semanal dorado intacto
check(cmd.build_order(weekly, 7)["order"]["repeat"] == 1)
print(f"test_once_done: {ok} comprobaciones OK")
