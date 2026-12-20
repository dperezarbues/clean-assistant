# -*- coding: utf-8 -*-
# «Empezar a la hora exacta» (on_time) y ajustes recordados por habitación.
import json, os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["TZ"] = "UTC"
time.tzset()
TMP = tempfile.mkdtemp()
os.environ.update({"CONGA_MODE": "mock", "DATA_DIR": TMP, "MQTT_HOST": ""})
os.chdir(TMP)
from backend import schedules as S
from backend import steps as ST
from backend.room_defaults import RoomDefaults

# ---- puro: derive_exec / is_native / rooms_to_steps ----
rooms = [{"room": 17, "fan": "Turbo", "water": "Off", "mop": "Off"}]
sat = {"id": "cocina_sabado", "name": "Cocina", "time": "09:00", "days": ["sab"], "rooms": rooms, "orderid": 1712345678}
assert S.derive_exec(sat) == "robot" and S.is_native(sat)
assert S.derive_exec({**sat, "on_time": False}) == "robot"
assert S.derive_exec({**sat, "on_time": True}) == "ca" and not S.is_native({**sat, "on_time": True})
one = {**sat, "on_time": True, "rooms": [{"room": 17, "fan": "Eco", "water": "Medio", "mop": "Fuerte", "twice": True}]}
S.apply_on_time(one)
assert one["steps_from_rooms"] and len(one["steps"]) == 1 and one["steps"][0]["settings"]["mop"] == "Fuerte"
assert ST.validate_plan(one, [{"id": 17}]) == []
n = ST.steps_of(one)[0]["settings"]
assert (n["fan"], n["water"], n["mop"], n["twice"]) == ("Eco", "Medio", "Fuerte", True), n
multi = {"on_time": True, "rooms": [
    {"room": 1, "fan": "Eco", "water": "Off", "mop": "Off"}, {"room": 2, "fan": "Eco", "water": "Off", "mop": "Off"},
    {"room": 3, "fan": "Turbo", "water": "Alto", "mop": "Potente", "twice": True}]}
S.apply_on_time(multi)
assert [s["target"]["rooms"] for s in multi["steps"]] == [[1, 2], [3]], multi["steps"]
assert multi["steps"][1]["settings"]["twice"] is True and multi["steps"][0]["settings"]["mode"] == "vacuum"
off = {"on_time": False, "rooms": rooms, "steps_from_rooms": True}
S.apply_on_time(off)
assert "steps" not in off and "steps_from_rooms" not in off

# ---- RoomDefaults ----
rd = RoomDefaults(os.path.join(TMP, "rd.json"))
assert rd.get(7) == {}
assert rd.update(7, {"3": {"fan": "Eco", "water": "Bajo", "mop": "Off", "twice": True}, 4: {"fan": "NoExiste"}}) == 1
assert RoomDefaults(os.path.join(TMP, "rd.json")).get(7) == {3: {"fan": "Eco", "water": "Bajo", "mop": "Off", "twice": True}}
assert rd.update(7, {3: {"fan": "Eco"}}) == 0          # sin cambios no reescribe
assert rd.get(8) == {}

# ---- API ----
import backend.app as A
from fastapi.testclient import TestClient
c = TestClient(A.app)
sent = []
_orig = A.robot.command
def rec(control):
    sent.append(control); return _orig(control)
A.robot.command = rec
def kinds(): return [x.get("control") for x in sent]
post = lambda path, body=None: c.post(path, json=body or {})

# sábado nativo SIN on_time (con id/orderid): sigue nativo, orden dorada
r = post("/api/schedules/save", {"plan": dict(sat)}).json()
assert r["ok"] and r["plan"]["exec"] == "robot" and "on_time" not in r["plan"], r
assert kinds() == ["setOrder6090"] and sent[0]["order"]["orderid"] == 1712345678 and sent[0]["order"]["weekday"] == 64, sent
sent.clear()
# re-guardarlo sin el campo tampoco lo cambia
r = post("/api/schedules/save", {"plan": dict(sat)}).json()
assert r["plan"]["exec"] == "robot" and kinds() == ["setOrder6090"]
sent.clear()

# plan nuevo (sin id) sin on_time: por defecto «hora exacta» -> CA, sin setOrder, con pasos por ajustes
r = post("/api/schedules/save", {"plan": {"name": "Tarde", "time": "18:00", "days": ["lun", "mar"], "rooms": [
    {"room": 5, "fan": "Eco", "water": "Off", "mop": "Off"},
    {"room": 6, "fan": "Turbo", "water": "Alto", "mop": "Potente", "twice": True}]}}).json()
p = r["plan"]
assert r["ok"] and p["on_time"] is True and p["exec"] == "ca" and len(p["steps"]) == 2, r
assert "setOrder6090" not in kinds() and "deleteOrder6090" not in kinds(), kinds()
assert p["steps"][1]["settings"]["twice"] is True and p["steps"][1]["settings"]["fan"] == "Turbo"
assert p in [x for x in A._ca_plans()] or any(x["id"] == p["id"] for x in A._ca_plans())
# un solo room con on_time explícito: CA, sin orden
sent.clear()
r = post("/api/schedules/save", {"plan": {"name": "Una", "time": "08:00", "days": ["mie"], "on_time": True,
                                          "rooms": [{"room": 5, "fan": "Normal", "water": "Medio", "mop": "Estándar"}]}}).json()
assert r["plan"]["exec"] == "ca" and len(r["plan"]["steps"]) == 1 and kinds() == [], (r, kinds())
# on_time false explícito en plan nuevo: nativo
r = post("/api/schedules/save", {"plan": {"name": "Nativa", "time": "07:00", "days": ["jue"], "on_time": False,
                                          "rooms": [{"room": 5, "fan": "Normal", "water": "Medio", "mop": "Estándar"}]}}).json()
assert r["plan"]["exec"] == "robot" and kinds() == ["setOrder6090"], (r, kinds())
sent.clear()
# nativo -> on_time: se borra del robot y deja de ser nativo
nid = r["plan"]["id"]
r = post("/api/schedules/save", {"plan": {**r["plan"], "on_time": True}}).json()
assert r["plan"]["exec"] == "ca" and kinds() == ["deleteOrder6090"], (r["plan"], kinds())

# ajustes por habitación recordados al guardar planes
def rooms_of(d): return {int(k): v for k, v in d["rooms"].items()}
d = c.get("/api/room_defaults").json()
assert d["ok"] and set(d["global"]) == {"fan", "water", "mop", "twice"}, d
rr = rooms_of(d)
assert rr[6] == {"fan": "Turbo", "water": "Alto", "mop": "Potente", "twice": True}, d
assert rr[5]["fan"] == "Normal"                 # lo último guardado manda (plan «Nativa»)
# POST explícito + round-trip
r = post("/api/room_defaults", {"rooms": {"9": {"fan": "Eco", "water": "Off", "mop": "Off", "twice": False}}}).json()
assert r["ok"] and rooms_of(r)[9] == {"fan": "Eco", "water": "Off", "mop": "Off", "twice": False}
r = post("/api/room_defaults", {"room": 10, "fan": "Turbo"}).json()
assert rooms_of(r)[10]["fan"] == "Turbo"
assert post("/api/room_defaults", {"rooms": [1]}).json()["ok"] is False
# limpieza manual de habitaciones: recuerda los ajustes globales
A.mqtt.prefs.update({"fan": "Eco", "water": "Bajo", "mop": "Estándar"})
post("/api/command", {"action": "clean_rooms", "rooms": [11, 12], "twice": True})
assert rooms_of(c.get("/api/room_defaults").json())[11] == {"fan": "Eco", "water": "Bajo", "mop": "Estándar", "twice": True}
# sobrevive a recargar
assert RoomDefaults(os.path.join(TMP, "room_defaults.json")).get(A._active_map()).get(6)["fan"] == "Turbo"
print("OK on_time + room_defaults")
