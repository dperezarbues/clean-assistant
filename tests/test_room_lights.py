"""Luces de habitación (notes/78 I3): camera_dark con histéresis, sondeo solo activo, room_now_id,
next_room por destino del planificador (RobEyeRobot.locate + RoomLights.on_planner_target)."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend.mock import MockRobot
from backend.schedules import ScheduleStore
from backend.mqtt_bridge import MqttBridge
from backend.room_lights import RoomLights, dark_state
from conga_core.robeye.robot import RobEyeRobot


class FakeClient:
    def __init__(self): self.pubs = []
    def publish(self, topic, payload, retain=False): self.pubs.append((topic, payload, retain))
    def subscribe(self, sub): pass
    def last(self, topic):
        v = [p for t, p, _ in self.pubs if t == topic]
        return v[-1] if v else None


# --- 1. histéresis pura ---
assert dark_state("unknown", 960, True, 1) == "ON"
assert dark_state("ON", 899, True, 1) == "OFF"
assert dark_state("ON", 949, True, 1) == "ON"        # entre 900 y 950 mantiene
assert dark_state("OFF", 949, True, 1) == "OFF"
assert dark_state("OFF", 950, True, 1) == "ON"
assert dark_state("unknown", 920, True, 1) == "unknown"   # sin historia, entre medias
assert dark_state("ON", 960, False, 1) == "unknown"        # no streaming
assert dark_state("ON", 960, True, 15) == "unknown"        # muestra vieja
assert dark_state("ON", None, True, 1) == "unknown"

# --- 2. RobEyeRobot.locate: dos habitaciones + base; marco y (areas con y invertida) ---
rb = object.__new__(RobEyeRobot)
def sq(i, x0, x1):   # cuadrado en marco 'area' (y invertida): y de -1000 a 0
    return {"id": i, "area_type": "room", "area_state": "active",
            "points": [{"x": x0, "y": -1000}, {"x": x1, "y": -1000}, {"x": x1, "y": 0}, {"x": x0, "y": 0}]}
rb._areas = [sq(2, 0, 1000), sq(3, 1000, 2000)]
rb._to_ca = {2: 2, 3: 3}
rb._dock = {"x": 100, "y": -100, "heading": 0}
# pose cruda: y1 = +y (se invierte) -> (500, 500) cae en la sala 2; (1500, 500) en la 3
assert rb.locate(500, 500) == ("room", 2)
assert rb.locate(1500, 500) == ("room", 3)
assert rb.locate(100, 100) == ("dock", None)        # junto a la base (y invertida = -100)
assert rb.locate(5000, 5000) == (None, None)
assert rb.locate(1500, -500, "area") == ("room", 3)  # marco de áreas: y ya invertida
assert rb.locate(1.0, -1.0, "m") == ("room", 2)      # metros (y ya invertida)
try:
    rb.locate(0, 0, "x"); raise SystemExit("frame inválido debería fallar")
except ValueError:
    pass

# --- 3. bridge + lights con robot simulado ---
ENV = {"MQTT_HOST": "localhost", "CAMSTREAM_TOKEN": "SECRETTOKEN", "CAMSTREAM_URL": "http://cam:8090/"}
def env(k, d=None): return ENV.get(k, d)
rooms = {2: {"name": "Cocina"}, 3: {"name": "Salón"}}
robot = MockRobot()
robot.locate = rb.locate
tmp = os.path.join(tempfile.gettempdir(), "ca_sched_lights.json")
if os.path.exists(tmp): os.remove(tmp)
br = MqttBridge(robot, ScheduleStore(tmp), env, lambda: 1, lambda: rooms)
fake = FakeClient(); br.client = fake
logs = []; br.log = logs.append
N = br.node
assert br.lights.url == "http://cam:8090"

calls = []
light = {"age_s": 1.2, "gain_now": 960, "gain_min_30s": 958, "gain_min_120s": 958}
def fetch():
    calls.append(1); return dict(light)
br.lights._fetch = fetch
br.lights._fetch_target = lambda: {"wall": None, "g": None}

# sondeo solo activo
robot.state.state = "docked"
br.lights.poll_once()
assert not calls, "no debe sondear con el robot en la base"
assert json.loads(fake.last(f"conga/{N}/light"))["streaming"] is False
assert fake.last(f"conga/{N}/camera_dark") == "unknown"

robot.state.state = "cleaning"
br.lights.poll_once()
assert len(calls) == 1
assert fake.last(f"conga/{N}/camera_dark") == "ON"
assert json.loads(fake.last(f"conga/{N}/light"))["gain_min_30s"] == 958
light["gain_min_30s"] = 920; br.lights.poll_once()
assert fake.last(f"conga/{N}/camera_dark") == "ON"        # hold
light["gain_min_30s"] = 400; br.lights.poll_once()
assert fake.last(f"conga/{N}/camera_dark") == "OFF"
light["gain_min_30s"] = 920; br.lights.poll_once()
assert fake.last(f"conga/{N}/camera_dark") == "OFF"       # hold
light["age_s"] = 30; br.lights.poll_once()
assert fake.last(f"conga/{N}/camera_dark") == "unknown"   # muestra vieja
assert json.loads(fake.last(f"conga/{N}/light"))["streaming"] is False
def boom(): raise OSError("caído")
br.lights._fetch = boom
robot.state.state = "returning"; br.lights.poll_once()
assert fake.last(f"conga/{N}/camera_dark") == "unknown"
assert not any("SECRETTOKEN" in l for l in logs), "el token no debe salir en el log"

# room_now_id junto a room_now
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
br.publish_state()
assert fake.last(f"conga/{N}/room_now_id") == "2"
robot.state.state = "docked"; br.publish_state()
assert fake.last(f"conga/{N}/room_now_id") == ""

# --- 4. next_room por destino ---
L = br.lights
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
assert L.on_planner_target(500, 500) is False              # misma habitación: sin cambio
assert fake.last(f"conga/{N}/next_room") is None
assert L.on_planner_target(1500, 500) == 3                 # otra habitación
assert fake.last(f"conga/{N}/next_room") == "Salón"
assert fake.last(f"conga/{N}/next_room_id") == "3"
assert L.on_planner_target(500, 500) is False              # misma que la actual: no cambia next
assert fake.last(f"conga/{N}/next_room_id") == "3"
assert L.on_planner_target(5000, 5000) is False            # fuera de habitaciones: sin cambio
# llega a la habitación: se limpia
robot.state.cleaning_room = 3; br.publish_state()
assert fake.last(f"conga/{N}/next_room_id") == ""
assert fake.last(f"conga/{N}/next_room") == ""
# base -> vacío
assert L.on_planner_target(500, 500) == 2
assert fake.last(f"conga/{N}/next_room_id") == "2"
robot.state.state = "returning"
assert L.on_planner_target(100, 100) is None
assert fake.last(f"conga/{N}/next_room_id") == ""
# fin de limpieza: se limpia
robot.state.state = "cleaning"; robot.state.cleaning_room = 3
assert L.on_planner_target(500, 500) == 2
robot.state.state = "docked"; br.publish_state()
assert fake.last(f"conga/{N}/next_room_id") == ""
# destino con robot inactivo o ts viejo: ignorado
assert L.on_planner_target(500, 500) is False
robot.state.state = "cleaning"
assert L.on_planner_target(500, 500, ts=1.0) is False

# --- 4b. poll_target: destino de camstream /target, confirmado dos veces ---
tgt = {"wall": 1000, "g": [1.0, -1.0]}
L._fetch_target = lambda: dict(tgt)
robot.state.state = "cleaning"; robot.state.cleaning_room = 2
L._set_next(None); L._tgt_wall = None; L._tgt_cand = None
t0 = L._clock()
tgt.update(wall=t0 - 5, g=[3.0, -1.0])
assert L.poll_target() is False and fake.last(f"conga/{N}/next_room_id") == ""   # 1ª vez: candidato
assert L.poll_target() is False                                                   # mismo wall: ignorado
tgt.update(wall=t0 - 3)
assert L.poll_target() == 3 and fake.last(f"conga/{N}/next_room_id") == "3"     # 2ª vez, otra llamada de ruta
tgt.update(wall=t0 - 2, g=[1.0, -1.0])                                             # destino en la habitación actual
assert L.poll_target() is False and fake.last(f"conga/{N}/next_room_id") == "3"
def boom_t(): raise OSError("x")
L._fetch_target = boom_t
assert L.poll_target() is False

# --- 5. descubrimiento + retirada ---
br.publish_discovery()
cfg = {t: json.loads(p) for t, p, _ in fake.pubs if t.endswith("/config") and p}
for obj in ("room_now_id", "next_room", "next_room_id", "light"):
    assert any(t.endswith(f"_{obj}/config") for t in cfg), obj
cd = [c for t, c in cfg.items() if t.endswith("_camera_dark/config")][0]
assert cd["state_topic"] == f"conga/{N}/camera_dark" and cd["payload_on"] == "ON"
br._clear_discovery("conga_old")
cleared = {t for t, p, _ in fake.pubs if t.endswith("/config") and not p}
assert "homeassistant/binary_sensor/conga_old_camera_dark/config" in cleared
print("test_room_lights OK")
