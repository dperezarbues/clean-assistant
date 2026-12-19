# -*- coding: utf-8 -*-
# Integración (chunk F): app.py + secuenciador + horarios CA / nativos, con MockRobot y reloj falso.
# Sin lifespan (no hay bucle de fondo): los ticks los damos nosotros; el WS se prueba al final con lifespan.
import datetime, json, os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["TZ"] = "UTC"
time.tzset()
TMP = tempfile.mkdtemp()
os.environ.update({"CONGA_MODE": "mock", "DATA_DIR": TMP, "MQTT_HOST": ""})
os.chdir(TMP)
import backend.app as A
from fastapi.testclient import TestClient

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

c = TestClient(A.app)
sent = []
_orig = A.robot.command
def rec(control):
    sent.append(control)
    return _orig(control)
A.robot.command = rec
def kinds(): return [x.get("control") for x in sent]
def reset(): sent.clear()
def post(path, body=None): return c.post(path, json=body or {})

class Clock:
    def __init__(self): self.t = time.time()
    def __call__(self): return self.t
clk = Clock()
A.sq.now = clk
def run_ticks(n, dt=1.0, each=None):
    for _ in range(n):
        clk.t += dt
        A.sq.tick()
        if each: each()

# ---------- 1. Sábado nativo: exactamente como antes (orden dorada) ----------
GOLDEN = {'control': 'setOrder6090', 'order': {'orderid': 1712345678, 'order_name': 'Cocina sabado 9:00', 'enable': 1,
    'repeat': 1, 'weekday': 64, 'day_time': 540, 'mapid': A._active_map(), 'mapName': 'Interior', 'is_global': 0,
    'clean_type': 0, 'arealist': [], 'virwallList': [], 'roomPer': [{'material_type': 2, 'room_id': 17,
    'sweep_mode': 0, 'room_name': '', 'waterlevel': 10, 'windpower': 3, 'carpet': 0, 'twiceclean': 0,
    'shake_shift': 0, 'cleanmode': 0, 'room_type': 0}]}}
sat = {"id": "cocina_sabado", "name": "Cocina sabado 9:00", "time": "09:00", "days": ["sab"], "orderid": 1712345678,
       "rooms": [{"room": 17, "fan": "Turbo", "water": "Off", "mop": "Off"}]}
r = post("/api/schedules/save", {"plan": dict(sat)}).json()
check(r["ok"] and r["plan"]["exec"] == "robot" and any(p["id"] == "cocina_sabado" for p in r["schedules"]), r)
check(kinds() == ["setOrder6090"] and sent[0] == GOLDEN, (kinds(), sent))
reset()
# toggle nativo: se reenvía la orden con enable 0; reconcile no la vuelve a subir si el robot ya la tiene
r = post("/api/schedules/toggle", {"id": "cocina_sabado", "enable": False}).json()
check(r["ok"] and kinds() == ["setOrder6090"] and sent[0]["order"]["enable"] == 0 and sent[0]["order"]["orderid"] == 1712345678)
post("/api/schedules/toggle", {"id": "cocina_sabado", "enable": True}); reset()
# «Ejecutar» un plan nativo sigue el camino de siempre (run_controls: fan/water/mop + setRoomClean)
r = post("/api/schedules/run", {"id": "cocina_sabado"}).json()
check(r["ok"] and r["rooms"] == [17] and "setRoomClean" in kinds() and not A.sq.active, (r, kinds()))
A.robot.state.state = "docked"; reset()

# ---------- 2. Validación de «una vez» y pasos ----------
today = datetime.date.fromtimestamp(clk.t)
r = post("/api/schedules/save", {"plan": {"name": "viejo", "time": "09:00", "once": True, "days": ["lun"],
                                          "date": (today - datetime.timedelta(days=1)).isoformat(),
                                          "rooms": [{"room": 1}]}})
check(r.status_code == 400 and r.json()["ok"] is False and "error" in r.json(), r.text)
r = post("/api/schedules/save", {"plan": {"name": "lejos", "time": "09:00", "once": True, "days": ["lun"],
                                          "date": (today + datetime.timedelta(days=30)).isoformat(),
                                          "rooms": [{"room": 1}]}})
check(r.status_code == 400 and r.json()["ok"] is False, r.text)
r = post("/api/schedules/save", {"plan": {"name": "mal paso", "time": "09:00", "days": ["lun"],
                                          "steps": [{"target": {"type": "zones", "zones": []}}]}})
check(r.status_code == 400 and r.json()["ok"] is False, r.text)
check(not [k for k in kinds() if k == "setOrder6090"], kinds())

# ---------- 3. Plan CA: no se sube al robot; nativo -> CA borra el del robot ----------
steps2 = [{"id": "s1", "label": "Aspirar", "target": {"type": "all"}, "settings": {"mode": "vacuum"}, "gap_s": 0},
          {"id": "s2", "label": "Fregar", "target": {"type": "all"}, "settings": {"mode": "both"}, "gap_s": 0}]
r = post("/api/schedules/save", {"plan": {"name": "Doble", "time": "11:00", "days": ["lun", "mar"], "steps": steps2}}).json()
check(r["ok"] and r["plan"]["exec"] == "ca" and "setOrder6090" not in kinds(), (r, kinds()))
check(any(p["id"] == r["plan"]["id"] for p in r["schedules"]))
doble = r["plan"]["id"]
r = post("/api/schedules/toggle", {"id": doble, "enable": False}).json()
check(r["ok"] and "setOrder6090" not in kinds()); post("/api/schedules/toggle", {"id": doble, "enable": True})
check("setOrder6090" not in kinds() and "deleteOrder6090" not in kinds(), kinds())
reset()
r = post("/api/schedules/save", {"plan": {**sat, "steps": steps2}}).json()      # el sábado pasa a CA
check(r["ok"] and r["plan"]["exec"] == "ca" and kinds() == ["deleteOrder6090"], (r["plan"].get("exec"), kinds()))
check(sent[0]["orderid"] == 1712345678)
reset()
r = post("/api/schedules/save", {"plan": dict(sat)}).json()                      # y vuelve a nativo
check(r["plan"]["exec"] == "robot" and kinds() == ["setOrder6090"] and sent[0] == GOLDEN)
reset()
# reconcile: sube los nativos que falten y NUNCA los de CA
A.robot.orders = []
A._reconcile_schedules()
ups = [x["order"]["order_name"] for x in sent if x.get("control") == "setOrder6090"]
check(ups == ["Cocina sabado 9:00"], ups)
reset()
# borrar un plan CA no manda deleteOrder6090
r = post("/api/schedules/delete", {"id": doble}).json()
check(r["ok"] and not kinds(), kinds())
# backup: steps/once/exec sobreviven a export/import y exec se recalcula
post("/api/schedules/save", {"plan": {"name": "Doble", "time": "11:00", "days": ["lun"], "steps": steps2}})
exp = c.get("/api/config/export").json()
check(any(p.get("steps") and p["exec"] == "ca" for p in exp["schedules"]), exp["schedules"])
reset()
r = post("/api/config/import", exp).json()
check(r["ok"] and kinds().count("setOrder6090") == 1, kinds())          # solo el sábado nativo

# ---------- 4. Secuencia manual: run / snapshot / skip / cancel ----------
A.robot.state.state, A.robot.state.battery, A.robot.state.online = "docked", 90, True
reset()
r = post("/api/sequence/run", {"steps": [{"target": {"type": "zones", "zones": []}}]}).json()
check(r["ok"] is False and "error" in r, r)
A.robot.state.state = "cleaning"
r = post("/api/sequence/run", {"steps": steps2, "name": "Rápida"}).json()
check(r["ok"] is False and "reposo" in r["error"], r)                 # robot ocupado: no arranca
A.robot.state.state = "docked"
r = post("/api/sequence/run", {"steps": steps2, "name": "Rápida"}).json()
check(r["ok"] is True, r)
g = c.get("/api/sequence").json()
check(g["run"]["status"] == "running" and g["run"]["steps_total"] == 2 and g["run"]["origin"] == "manual", g)
check(A.mqtt.sequence._last["status"] == "running")                   # HA recibe el snapshot
check(post("/api/sequence/run", {"steps": steps2}).json()["ok"] is False)   # una a la vez
run_ticks(30)                                                         # preflight -> apply -> launch -> cleaning
check(g and A.robot.state.state == "cleaning" and A.sq.run["phase"] in ("WAIT_START", "RUNNING"), A.sq.run["phase"])
check(len(kinds()) >= 3, kinds())
# stop de una persona (web «home») aborta la secuencia
r = post("/api/command", {"action": "home"}).json()
check(r["ok"] and A.sq.run["status"] == "aborted", A.sq.run["status"])
g = c.get("/api/sequence").json()
check(g["idle"] is True and g["last"]["status"] == "aborted", g)
check(A.mqtt.sequence._last["status"] == "aborted")
check(post("/api/sequence/cancel").json()["ok"] is False)             # ya no hay nada que cancelar
check(post("/api/sequence/skip").json()["ok"] is False)

# cancel y skip con una secuencia viva
A.robot.state.state = "docked"
post("/api/sequence/run", {"steps": steps2, "name": "Rápida"}); run_ticks(30)
reset()
r = post("/api/sequence/skip").json()
check(r["ok"] and A.cmd.home().get("control") in kinds(), (r, kinds()))     # skip manda home al robot
check(A.sq.active and A.sq.run["skipped"] == 1)
r = post("/api/sequence/cancel").json()
check(r["ok"] and A.sq.run["status"] == "aborted")

# ---------- 5. Ganchos de HA: plan_runner / canceller / skipper / stop+home por MQTT ----------
A.robot.state.state = "docked"
check(A.mqtt.sequence.run_plan(next(p for p in A.schedules.plans if p["exec"] == "ca")) is True)
check(A.sq.active and A.sq.run["origin"] == "ha")
A.mqtt.sequence._last = A._seq_snapshot()
run_ticks(30)
A.mqtt._vacuum_command("return_to_base")                             # HA «volver a la base» aborta
check(A.sq.run["status"] == "aborted", A.sq.run["status"])
A.robot.state.state = "docked"
check(A.mqtt.sequence.plan_runner("no_existe")["ok"] is False)
check(A.mqtt.sequence.plan_runner(next(p["id"] for p in A.schedules.plans if p["exec"] == "ca"))["ok"] is True)
check(A.mqtt.sequence.canceller()["ok"] is True and A.sq.run["status"] == "aborted")
check(A.mqtt.sequence.skipper()["ok"] is False)

# ---------- 6. Horario CA de «una vez»: dispara, termina y queda consumido ----------
now = datetime.datetime.fromtimestamp(clk.t)
hhmm = f"{now.hour:02d}:{now.minute:02d}"
r = post("/api/schedules/save", {"plan": {"id": "una_vez", "name": "Una vez", "time": hhmm, "once": True,
                                          "date": now.date().isoformat(), "steps": steps2}}).json()
check(r["ok"] and r["plan"]["exec"] == "ca" and r["plan"]["days"] == [A.cmd.day_key(now.date())], r)
for p in A.schedules.plans:                                # que ningún otro horario compita
    if p["id"] != "una_vez":
        p["enable"] = False
A.robot.state.state, A.robot.state.battery = "docked", 90
clk.t = now.replace(second=5, microsecond=0).timestamp()
check([p["id"] for p in A._ca_plans()] == ["una_vez"], [p["id"] for p in A._ca_plans()])
check(A.sq.check_schedules(A._ca_plans()) == ["una_vez"])
check(A.sq.run["origin"] == "schedule" and A.sq.run["once"] is True)

def drive_step(label):
    """Un paso completo con el MockRobot: lanza -> limpia 70 s -> vuelve -> base -> pausa."""
    for _ in range(60):
        run_ticks(1)
        if A.robot.state.state == "cleaning":
            break
    check(A.robot.state.state == "cleaning", f"{label}: no arrancó ({A.sq.run['phase']})")
    run_ticks(70, each=lambda: setattr(A.robot.state, "state", "cleaning"))
    A.robot.state.state = "docked"
    run_ticks(5)
drive_step("paso 1")
check(A.sq.run["idx"] == 1 and A.sq.active, A.sq.snapshot())
A.robot.state.state = "docked"
drive_step("paso 2")
check(A.sq.run["status"] == "done", A.sq.snapshot())
una = next(p for p in A.schedules.plans if p["id"] == "una_vez")
check(una["enable"] is False and una["last_run"]["status"] == "done", una)       # consumido
check(c.get("/api/sequence").json()["last"]["status"] == "done")
# el mismo minuto no se vuelve a disparar
una["enable"] = True
check(A.sq.check_schedules(A._ca_plans()) == [])
una["enable"] = False

# perdido: robot sin conexión toda la gracia -> «missed» y el «una vez» se consume
r = post("/api/schedules/save", {"plan": {"id": "perdido", "name": "Perdido", "time": hhmm, "once": True,
                                          "date": now.date().isoformat(), "steps": steps2}}).json()
A.robot.state.online = False
clk.t = now.replace(second=0, microsecond=0).timestamp() + 11 * 60
check(A.sq.check_schedules(A._ca_plans()) == [])
pd = next(p for p in A.schedules.plans if p["id"] == "perdido")
check(pd["enable"] is False and pd["last_run"]["status"] == "missed", pd)
check(A.sq.snapshot()["status"] == "missed" and A.mqtt.sequence._last["status"] == "missed")
A.robot.state.online = True

# ejecutar a mano un «una vez» NO lo consume
pd["enable"] = True
A.robot.state.state = "docked"
r = post("/api/schedules/run", {"id": "perdido"}).json()
check(r["ok"] and A.sq.run["origin"] == "manual", r)
post("/api/sequence/cancel")
check(next(p for p in A.schedules.plans if p["id"] == "perdido")["enable"] is True)

# ---------- 7. Historial: etiqueta de paso de secuencia ----------
from backend.history import sequence_session
check(sequence_session("Doble · paso 1/2", "schedule") == {"type": "programada", "sched": "Doble · paso 1/2", "seq": True})
check(sequence_session("x", "ha")["type"] == "manual")
A.robot.state.state = "docked"
A.sq.run = None; A.sq.last_fired = {}
A.sq.start(steps2, "Etiqueta", "schedule", "una_vez")
A.sq.tick(); run_ticks(40)
check(A._clean_trigger["seq"] and A._clean_trigger["seq"]["label"] == "Etiqueta · paso 1/2"
      and A._clean_trigger["seq"]["origin"] == "schedule", A._clean_trigger)
A.sq.user_event("cancel")

# ---------- 8. WS: mensaje {type:'sequence'} ----------
A.robot.state.state = "docked"
with TestClient(A.app) as c2:
    with c2.websocket_connect("/ws") as ws:
        types = []
        for _ in range(12):
            try:
                m = json.loads(ws.receive_text())
            except Exception:
                break
            types.append(m["type"])
            if m["type"] == "sequence":
                break
        check("sequence" in types, types)                         # hay última secuencia: se manda al conectar
        r = c2.post("/api/sequence/run", json={"steps": steps2, "name": "WS"}).json()
        check(r["ok"], r)
        got = None
        for _ in range(40):
            m = json.loads(ws.receive_text())
            if m["type"] == "sequence" and m["run"].get("name") == "WS":
                got = m["run"]; break
        check(got and got["status"] == "running" and "idx" in got and "steps_total" in got, got)
        c2.post("/api/sequence/cancel")
print(f"test_app_sequence_api: {ok} comprobaciones OK")
