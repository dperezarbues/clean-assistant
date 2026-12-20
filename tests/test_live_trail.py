# -*- coding: utf-8 -*-
# conga/<node>/live (recorrido + zona limpiada, pref live_trail_mqtt) y pose publicada desde broadcast_map.
import asyncio, base64, json, os, sys, tempfile, types
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["MQTT_HOST"] = "localhost"
from backend import live_trail as lt
from backend.mock import MockRobot
from backend.schedules import ScheduleStore
from backend.mqtt_bridge import MqttBridge
from conga_core.map import CLEANED_OFFSET

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

W, H, X0, Y0 = 120, 80, 215, 365
ROOMS = [{"id": 16, "name": "Entrada", "named": True}, {"id": 18, "name": "Salón", "named": True},
         {"id": 66, "name": "", "named": False}]        # 66 = 16 + 50, segmento sin nombre


def make_map(cleaned=(), robot=(10.0, 10.0, 0.5)):
    g = bytearray(W * H)
    for y in range(10, 70):
        for x in range(10, 110):
            g[y * W + x] = 16
    for (x, y, rid) in cleaned:                          # celdas limpiadas (coords recortadas)
        g[y * W + x] = rid + CLEANED_OFFSET
    return {"name": "T", "bbox": [X0, Y0, W, H], "cells_b64": base64.b64encode(bytes(g)).decode(),
            "rooms": ROOMS, "robot": {"x": robot[0], "y": robot[1], "angle": robot[2]},
            "charger": {"x": 5.0, "y": 5.0, "angle": 0},
            "world": {"min_x": -20.0, "min_y": -20.0, "res": 0.05}, "sample": False}

def block(x0, y0, w, h, rid=16):
    return [(x, y, rid) for y in range(y0, y0 + h) for x in range(x0, x0 + w)]

# ---- 1. formula metros -> celdas == la de build_map (pose) ----
m = make_map()
mx, my = -20.0 + (X0 + 10.0) * 0.05, -20.0 + (Y0 + 20.0) * 0.05      # celda recortada (10, 20)
check(lt.trail_to_cells([[mx, my]], m) == [[10.0, 20.0]], lt.trail_to_cells([[mx, my]], m))
from conga_core.map import build_map
info = {"grid": bytearray(400 * 300), "rooms": [(16, "E", "r", 1)], "map_name": "x",
        "params": {"min_x": -20.0, "min_y": -20.0, "res": 0.05}, "robot": {"x": mx, "y": my, "angle": 0}}
for y in range(100, 110):
    for x in range(200, 240):
        info["grid"][y * 400 + x] = 16
bm = build_map(info, 400, 300)
bx, by = bm["bbox"][0], bm["bbox"][1]
cx = (mx + 20.0) / 0.05 - bx; cy = (my + 20.0) / 0.05 - by
check(bm["robot"]["x"] == round(cx, 1) and bm["robot"]["y"] == round(cy, 1), (bm["robot"], cx, cy))
check(lt.trail_to_cells([[mx, my]], bm) == [[round(cx, 1), round(cy, 1)]], "traza == pose")

# ---- 2. cleaned: id+50, run-length, ds ----
cells = lt.cleaned_cells(make_map(block(20, 20, 5, 2) + [(40, 30, 16)]))
check(len(cells) == 11 and (20 + X0, 20 + Y0) in cells, len(cells))
check(lt.cleaned_cells(make_map([(1, 1, 99)])) == set(), "valor sin habitación no cuenta")
runs = lt.cleaned_runs(cells, X0, Y0, 1)
check(sorted(runs) == [[20, 20, 5], [21, 20, 5], [30, 40, 1]], runs)
r4 = lt.cleaned_runs(cells, X0, Y0, 4)
check(r4 == [[5, 5, 2], [7, 10, 1]], r4)            # bloque 4x4: x 20-24 -> bloques 5,6; y 20,21 -> 5
check(lt.thin(list(range(1000)), 300)[0] == 0 and lt.thin(list(range(1000)), 300)[-1] == 999
      and len(lt.thin(list(range(1000)), 300)) == 300, "thin")

# ---- 3. payload: esquema ----
tr = [[-20 + (X0 + 10 + i) * 0.05, -20 + (Y0 + 10) * 0.05] for i in range(25)]
s = lt.build_payload(run=1766057274, state="cleaning", t=1766057294, map_id=1752848496,
                     m=make_map(block(20, 20, 5, 2)), trail_m=tr, base=set())
p = json.loads(s)
check(set(p) == {"v", "run", "state", "t", "map", "frame", "bbox", "robot", "trail", "trail_n",
                 "cleaned", "cleaned_cells"}, sorted(p))       # sin trail_seq: sin campos de secuencia
check(p["v"] == 1 and p["frame"] == "cells" and p["bbox"] == [X0, Y0, W, H] and p["trail_n"] == 25
      and len(p["trail"]) == 25 and p["robot"] == [10.0, 10.0, 0.5] and p["cleaned_cells"] == 10, p)
check(set(p["cleaned"]) == {"ds", "w", "h", "runs"} and p["cleaned"]["ds"] == 1
      and p["cleaned"]["w"] == W and p["cleaned"]["h"] == H, p["cleaned"])
check(" " not in s.replace('"Entrada"', ""), "separadores compactos")

# ---- 4. tope 16 KB: primero ds, luego traza ----
import random
random.seed(1)
big = [(x, y, 16) for y in range(10, 70) for x in range(10, 110) if (x + y) % 2 == 0]   # tablero: 3000 runs de 1 celda
mbig = make_map(big)
s = lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=mbig, trail_m=[], base=set(), cap=2_000_000)
check(json.loads(s)["cleaned"]["ds"] == 1 and len(s) > lt.LIVE_CAP_BYTES, "sin tope seria > 16 KB")
s = lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=mbig, trail_m=[], base=set())
pj = json.loads(s)
check(len(s.encode()) <= lt.LIVE_CAP_BYTES and pj["cleaned"]["ds"] in (2, 4, 8), (len(s), pj["cleaned"]["ds"]))
check(pj["cleaned_cells"] == len(big), "cleaned_cells cuenta celdas reales, no bloques")
longtr = [[-20 + (X0 + 10 + (i % 90)) * 0.05, -20 + (Y0 + 10 + i // 90) * 0.05] for i in range(1000)]
s = lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=make_map(), trail_m=longtr, base=set())
pj = json.loads(s)
check(len(pj["trail"]) == 300 and pj["trail_n"] == 1000 and len(s.encode()) <= lt.LIVE_CAP_BYTES, len(pj["trail"]))
cap = 3000                                     # tope pequeño forzado: ds al máximo y luego aclara la traza
s = lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=mbig, trail_m=longtr, base=set(), cap=cap)
pj = json.loads(s)
check(pj["cleaned"]["ds"] == 8 or len(s.encode()) <= cap, "ds sube antes de aclarar")
s2 = lt.build_payload(run=1, state="cleaning", t=2, map_id=3, m=make_map(block(10, 10, 60, 40)),
                      trail_m=longtr, base=set(), cap=1500)
pj2 = json.loads(s2)
check(len(pj2["trail"]) < 300 and len(s2.encode()) <= 1500, (len(pj2["trail"]), len(s2)))

# ---- 5. puente: pref, run, base, rate, final ----
class FakeClient:
    def __init__(self): self.pubs = []
    def publish(self, topic, payload, retain=False): self.pubs.append((topic, payload, retain))
    def subscribe(self, sub): pass

ENV = {"MQTT_HOST": "localhost", "ROBOT_DID": "999888"}
mock = MockRobot()
sched = ScheduleStore(os.path.join(tempfile.mkdtemp(), "s.json"))
br = MqttBridge(mock, sched, lambda k, d=None: ENV.get(k, d), lambda: 1752848496, lambda: {16: {"name": "Entrada"}})
fc = FakeClient(); br.client = fc
mock.state.state = "docked"; mock.state.online = True
mock.trail = []
mock.map = make_map(block(30, 30, 10, 10))       # restos de la limpieza ANTERIOR (id+50 ya en la rejilla)
def live(): return [(t, p) for t, p, r in fc.pubs if t.endswith("/live")]
def disc(): return [(t, p) for t, p, r in fc.pubs if t.endswith("_live/config")]

br.publish_live(force=True); br.publish_state()
check(live() == [], "pref apagada: no publica nada")
br.publish_discovery()
check(live() == [] and all(p == "" for _, p in disc()), "pref apagada: sin sensor (config vacía)")

br.live_trail_mqtt = True
br.publish_discovery()
d = [json.loads(p) for _, p in disc() if p]
check(len(d) == 1 and d[0]["json_attributes_topic"].endswith("/live") and d[0]["name"] == "Recorrido"
      and d[0]["value_template"] == "{{ value_json.run }}" and "device" in d[0], d)
n0 = len(live())
check(n0 == 0, "docked sin run previo: no publica")

# docked -> cleaning: payload vacío inmediato, con run nuevo
clk = [1000.0]
import backend.mqtt_bridge as MB
MB.time = types.SimpleNamespace(time=lambda: clk[0])
mock.state.state = "cleaning"
mock.map = make_map(block(30, 30, 10, 10), robot=(11.0, 11.0, 0))
br.publish_state()
L = live()
check(len(L) == 1, len(L))
p = json.loads(L[0][1]); check(p["run"] == 1000 and p["trail"] == [] and p["cleaned"]["runs"] == []
                               and p["cleaned_cells"] == 0 and p["state"] == "cleaning", p)
check([r for t, _, r in fc.pubs if t.endswith("/live")][-1] is True, "retenido")
# frames dentro de 5 s: limitados; con trail/cleaned nuevos y sin los restos del run anterior
mock.trail = [[-20 + (X0 + 12) * 0.05, -20 + (Y0 + 12) * 0.05]]
mock.map = make_map(block(30, 30, 10, 10) + block(50, 50, 4, 3), robot=(12.0, 12.0, 0))
clk[0] = 1003.0; br.publish_live()
check(len(live()) == 1, "min 5 s")
clk[0] = 1006.0; br.publish_live()
p = json.loads(live()[-1][1])
check(len(live()) == 2 and p["run"] == 1000 and p["cleaned_cells"] == 12 and p["trail_n"] == 1
      and p["cleaned"]["runs"] == [[50, 50, 4], [51, 50, 4], [52, 50, 4]], p)    # sin los 100 de antes
# pausa y reanudación: mismo run
mock.state.state = "paused"; clk[0] = 1020.0; br.publish_state()
mock.state.state = "cleaning"; clk[0] = 1030.0; br.publish_state()
check(all(json.loads(x[1])["run"] == 1000 for x in live()), "reanudar conserva el run")
# fin: un único publish final, con traza conservada
mock.state.state = "docked"; clk[0] = 1031.0; br.publish_state()
nfin = len(live()); pf = json.loads(live()[-1][1])
check(pf["state"] == "docked" and pf["trail_n"] == 1 and pf["cleaned_cells"] == 12, pf)
clk[0] = 1100.0; br.publish_state(); br.publish_live()
check(len(live()) == nfin, "docked: nada más tras el final")
# nuevo run: id distinto, vacío inmediato y base = lo limpiado hasta ahora
mock.state.state = "cleaning"; mock.trail = []; clk[0] = 2000.0; br.publish_state()
p = json.loads(live()[-1][1])
check(p["run"] == 2000 and p["trail"] == [] and p["cleaned_cells"] == 0, p)
clk[0] = 2010.0; mock.map = make_map(block(30, 30, 10, 10) + block(50, 50, 4, 3) + block(60, 20, 2, 2))
br.publish_live()
p = json.loads(live()[-1][1])
check(p["cleaned_cells"] == 4 and p["cleaned"]["runs"] == [[20, 60, 2], [21, 60, 2]], p)
# pref apagada: retira sensor y vacía el topic retenido; nada más
br.set_live_trail(False)
check(live()[-1][1] == b"" and disc()[-1][1] == "", "apagar retira entidad y vacía el topic")
n = len(live()); mock.state.state = "paused"; clk[0] = 2100.0; br.publish_state(); br.publish_live(force=True)
check(len(live()) == n, "apagada: nada")

# ---- 6. broadcast_map publica la pose ----
from backend import app as A
calls = []
A.mqtt = types.SimpleNamespace(publish_pose=lambda: calls.append("pose"),
                               publish_map=lambda force=False: calls.append("map"),
                               publish_map_image=lambda *a, **k: calls.append("img"),
                               publish_live=lambda *a, **k: calls.append("live"))
A.robot.map = make_map(); A.robot.map_empty = False
A._remember_rooms = lambda: None
asyncio.run(A.broadcast_map())
check("pose" in calls and "map" in calls and "live" in calls and calls.index("pose") < calls.index("map"), calls)
# pref por API
saved = []
A._save_prefs = lambda: saved.append(1)
setl = []
A.mqtt.set_live_trail = lambda on: setl.append(on)
A.mqtt.live_trail_mqtt = False
r = asyncio.run(A.set_live_trail({"value": True}))
check(r["ok"] and A._ui_prefs["live_trail_mqtt"] is True and setl == [True] and saved, r)
check(A._ui_prefs.get("live_trail_mqtt") is True)
print("OK", ok)
