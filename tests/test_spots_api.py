# -*- coding: utf-8 -*-
# Puntos aprendidos (notes/27) cableados en la app: ciclo de limpieza -> evidencia -> puntos, REST,
# borrado de mapa, exportar/importar y la accion opcional de zona (pref spots_zone_action).
import asyncio, os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["MQTT_HOST"] = ""
from fastapi.testclient import TestClient
from backend import app as A

ok = 0
def check(c, msg=""):
    global ok
    assert c, msg
    ok += 1

cl = TestClient(A.app)           # sin 'with': no arranca el robot ni el lifespan
sent = []
A.robot.command = lambda c: sent.append(c)
A.robot.state.map_head_id = 111
A.robot.map = {"world": {"min_x": -20.0, "min_y": -20.0, "res": 0.05}, "bbox": [300, 300, 200, 200],
               "charger": {"x": 10.0, "y": 10.0}, "objects": []}     # base en (-20+310*.05, ...) = (-4.5, -4.5)
DOCK = (-4.5, -4.5)
check(abs(A._spots_charger_m()[0] - DOCK[0]) < 1e-9, A._spots_charger_m())

WIRE = {"id": 1, "type": 1003, "name": "wire", "x": 1.0, "y": 2.0, "cell": [10, 10]}
CHAIR = {"id": 2, "type": 1010, "name": "x", "x": 3.0, "y": 3.0, "cell": [20, 20]}

def run_clean(objects, t0, fault=False, wobble=False):
    """Simula una limpieza completa pasando por _track_session / _spots_sample como en vivo."""
    A._session[0] = None
    st = A.robot.state
    st.state = "cleaning"; st.area = 5.0; st.clean_time = 20; st.fault = 0
    A.robot.trail = [[0.0, 0.0]]
    A.robot.map["objects"] = objects
    A._track_session()
    ss = A._session[0]
    ss["start"] = t0
    for i in range(30):                                  # 60 s dando vueltas
        A.robot.trail.append([0.1 * i, 0.0])
        A._spots_sample()
    if fault:
        st.fault = 510
        A._spots_sample(); A._spots_sample()
        st.fault = 0
    st.state = "docked"
    A._session[0]["last_active"] = t0
    return A._track_session()

# ---- 1. ciclo de vida: tras 2 limpiezas con el mismo cable aparece un punto propuesto ----
check(cl.get("/api/spots").json()["spots"] == [], "vacio al inicio")
check(cl.get("/api/spots").json()["enabled"] is True and cl.get("/api/spots").json()["zone_action"] is False)
run_clean([WIRE, CHAIR], 1000.0)
j = cl.get("/api/spots").json()
check(len(j["spots"]) == 2, j)
w = [s for s in j["spots"] if s["kinds"]["wire"]][0]
check(w["status"] == "candidate" and w["n_runs"] == 1 and abs(w["x"] - 1.0) < 1e-6, w)
run_clean([dict(WIRE, x=1.05, y=2.02)], 2000.0)
j = cl.get("/api/spots").json()
w = [s for s in j["spots"] if s["kinds"]["wire"]][0]
check(w["n_runs"] == 2 and w["status"] == "candidate", w)      # 2 x 1.0 con un pelin de caida temporal < 2.0
run_clean([dict(WIRE, x=0.98, y=1.97)], 2500.0)
j = cl.get("/api/spots").json()
w = [s for s in j["spots"] if s["kinds"]["wire"]][0]
check(w["n_runs"] == 3 and w["status"] == "proposed" and w["score"] >= 2.0, w)
check(A.spots.runs[-1]["run_id"] == 2500, A.spots.runs)
SID = w["id"]
check(os.path.exists(os.path.join(os.environ["DATA_DIR"], "spots.json")), "persistido")

# fallo terminal con pose en la evidencia
ev = {}
orig = A.spots.add_run
A.spots.add_run = lambda mid, rid, e, now=None: (ev.update(e, mid=mid, rid=rid), orig(mid, rid, e, now))[1]
run_clean([], 3000.0, fault=True)
check(ev["rid"] == 3000 and ev["mid"] == 111 and len(ev["faults"]) == 1 and ev["faults"][0][2] == 510, ev.get("faults"))
check(len(ev["trail"]) > 20 and len(ev["trail"][0]) == 3, "trail (t,x,y)")
A.spots.add_run = orig
# desactivado: no recoge
A._ui_prefs["spots_enabled"] = False
n = len(A.spots.runs); run_clean([WIRE], 4000.0)
check(len(A.spots.runs) == n, "spots_enabled off -> sin evidencia")
A._ui_prefs["spots_enabled"] = True

# ---- 2. dismiss / approve / retire ----
r = cl.post("/api/spots/dismiss", json={"id": 99999}).json(); check(r["ok"] is False and r["error"] == "not_found")
r = cl.post("/api/spots/approve", json={"id": SID}).json()
check(r["ok"] and [s for s in r["spots"] if s["id"] == SID][0]["status"] == "approved", r)
check(not sent and not A.zones.zones, "aprobar no envia nada ni crea zonas")
r = cl.post("/api/spots/dismiss", json={"id": SID, "days": 30}).json()
check(r["ok"] and SID not in [s["id"] for s in r["spots"]] and r["dismissed"] == 1, r)
d = A.spots.get(SID)["dismissed_until"]; check(abs(d - (time.time() + 30 * 86400)) < 60, d)
r = cl.post("/api/spots/dismiss", json={"id": SID, "forever": True}).json()
check(A.spots.get(SID)["dismissed_until"] is None and A.spots.get(SID)["status"] == "dismissed")
r = cl.post("/api/spots/retire", json={"id": SID}).json()
check(r["ok"] and A.spots.get(SID)["status"] == "retired" and SID not in [s["id"] for s in r["spots"]])

# ---- 3. accion de zona: rechazos y caso permitido ----
OTHER = [s for s in cl.get("/api/spots").json()["spots"]][0]["id"]       # un punto vivo cualquiera
S = A.spots.get(OTHER); S["x"], S["y"] = 1.0, 2.0                          # lejos de la base
A.zones.zones = [{"id": 7, "kind": "nogo", "name": "previa", "mapid": 111, "points": [[0, 0], [1, 0], [1, 1], [0, 1]]},
                 {"id": 8, "kind": "nomop", "name": "otra", "mapid": 111, "points": [[5, 5], [6, 5], [6, 6], [5, 6]]}]
def zone(**kw): return cl.post("/api/spots/zone", json=dict({"id": OTHER}, **kw)).json()
check(zone()["error"] == "disabled", "pref apagada por defecto")
r = cl.post("/api/prefs/spots_zone_action", json={"value": True}).json(); check(r["spots_zone_action"] is True)
check(cl.get("/api/spots").json()["zone_action"] is True)
A.robot.state.state = "cleaning"
check(zone()["error"] == "not_docked" and not sent)
A.robot.state.state = "docked"
check(zone(size_m=0.7)["error"] == "bad_size")
check(cl.post("/api/spots/zone", json={"id": 424242}).json()["error"] == "not_found")
S["mapid"] = 222; check(zone()["error"] == "other_map"); S["mapid"] = 111
S["x"], S["y"] = DOCK[0] + 0.5, DOCK[1]
check(zone()["error"] == "near_dock" and not sent, "a 0,5 m de la base")
S["x"], S["y"] = 1.0, 2.0
m0 = A.robot.map; A.robot.map = None
check(zone()["error"] == "no_dock", "sin mapa no se puede comprobar la base"); A.robot.map = m0
r = zone(size_m=1.0)
check(r["ok"], r)
z = r["zone"]
check(z["kind"] == "nogo" and z["mapid"] == 111 and len(z["points"]) == 4, z)
xs = [p[0] for p in z["points"]]; ys = [p[1] for p in z["points"]]
check(abs(max(xs) - min(xs) - 1.0) < 1e-6 and abs((max(xs) + min(xs)) / 2 - 1.0) < 1e-6 and abs((max(ys) + min(ys)) / 2 - 2.0) < 1e-6, z)
check(len(A.zones.zones) == 3 and {7, 8} <= {q["id"] for q in A.zones.zones}, "zonas previas intactas")
check(len(sent) == 1 and sent[0].get("control") == "set_virwall" and sent[0]["VirwallCount"] == 3
      and {7, 8, z["id"]} == {v["ID"] for v in sent[0]["virwallList"]}, sent)   # grupo restricted completo: previa + nomop + nueva
check(A.spots.get(OTHER)["status"] == "approved" and A.spots.get(OTHER)["zone_id"] == z["id"])
check(zone()["error"] == "already" and len(sent) == 1, "no duplica")

# ---- 4. exportar / importar ----
exp = cl.get("/api/config/export").json()
check(exp["spots"]["v"] == 1 and len(exp["spots"]["spots"]) == len(A.spots.spots), "export incluye spots")
snap = [dict(s) for s in A.spots.spots]
A.spots.spots = []; A.spots.runs = []
r = cl.post("/api/config/import", json={"clean_assistant_export": 1, "spots": exp["spots"]}).json()
check(r["ok"] and [s["id"] for s in A.spots.spots] == [s["id"] for s in snap] and A.spots.runs, "round trip")
check(A.spots.next_id > max(s["id"] for s in snap))
r = cl.post("/api/config/import", json={"clean_assistant_export": 1, "spots": {"v": 99, "spots": []}}).json()
check(r["ok"] and len(A.spots.spots) == len(snap), "version desconocida se ignora")

# ---- 5. borrar mapa limpia los puntos ----
A.spots.spots.append({**snap[0], "id": 900, "mapid": 333})
A.house_maps.maps = [{"id": 333, "name": "otro"}]
A.robot.state.map_head_id = 111
r = cl.post("/api/maps/delete", json={"id": 333}).json()
check(r["ok"] and not [s for s in A.spots.spots if s["mapid"] == 333], "maps/delete -> remove_map")
check([s for s in A.spots.spots if s["mapid"] == 111], "los del otro mapa siguen")
r = cl.post("/api/prefs/spots_enabled", json={"value": False}).json()
check(r["spots_enabled"] is False and cl.get("/api/spots").json()["enabled"] is False)

# ---- 6. WebSocket: mensaje inicial y difusion ----
A._ui_prefs["spots_enabled"] = True
with cl.websocket_connect("/ws") as ws:
    got = {}
    for _ in range(12):
        m = ws.receive_json(); got[m["type"]] = m
        if "spots" in got: break
    check("spots" in got and got["spots"]["mapid"] == 111 and "spots" in got["spots"], list(got))

# ---- 7. chip de la capa en view.json + textos EN ----
check(cl.get("/api/view").json().get("spots") == 1, "ON por defecto")
cl.post("/api/view/set", json={"spots": 0}); check(cl.get("/api/view").json()["spots"] == 0)
cl.post("/api/view/set", json={"spots": 1})
check(cl.get("/api/spots/i18n?lang=en").json()["Aprobar"] == "Approve" and cl.get("/api/spots/i18n").json() == {})

print(f"OK {ok} comprobaciones")
